import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Literal

import sounddevice
import tyro
from PIL import Image
from pydantic import BaseModel, ValidationError, computed_field
from reccy import checks
from reccy.protocol import rpc

from .composition import AUDIO_CODECS, VIDEO_CODECS
from .config import Streamo
from .daemon import load_config
from .providers import ServiceCapability, adapter_for
from .recs_input import RecsConnection, RecsInspection
from .twitch_api import TwitchApiError
from .video_probe import VideoProbeError


class Check(BaseModel, frozen=True):
    name: str
    status: Literal['pass', 'fail', 'warning', 'skipped']
    detail: str


class Report(BaseModel, frozen=True):
    checks: list[Check]

    @computed_field
    @property
    def ok(self) -> bool:
        return not any(c.status == 'fail' for c in self.checks)


class PreflightOptions(BaseModel, frozen=True):
    """Inspect local readiness and print JSON without publishing or starting a daemon.

    Passing checks do not prove delivery to viewers. Skipped checks remain untested.
    """

    config: Path = Path('~/.config/streamo/config.toml')
    probe_device: bool = False
    """Briefly open and close the audio input. May compete with a running capture."""
    probe_remote: bool = False
    """Query supported provider health. May refresh stored OAuth credentials.

    Does not prepare a stream or change provider metadata.
    """


def main(argv: list[str] | None = None) -> int:
    options = tyro.cli(PreflightOptions, prog='streamo preflight', args=argv)
    try:
        config = load_config(options.config)
    except (OSError, ValueError) as error:
        detail = f'Could not load configuration ({type(error).__name__})'
        if isinstance(error, ValidationError):
            fields = [str(e['loc']) for e in error.errors(include_input=False)]
            detail += ': ' + ', '.join(fields)
        report = Report(
            checks=[Check(name='configuration', status='fail', detail=detail)]
        )
    else:
        report = check(
            config, probe_device=options.probe_device, probe_remote=options.probe_remote
        )
    print(report.model_dump_json(indent=2))
    return int(not report.ok)


def check(
    config: Streamo, *, probe_device: bool = False, probe_remote: bool = False
) -> Report:
    checks = [
        Check(name='configuration', status='pass', detail='Configuration validated')
    ]
    checks.extend(check_audio(config, probe_device=probe_device))
    checks.extend(check_media(config))
    checks.append(check_encoders(config))
    checks.append(check_storage(config))
    checks.extend(check_display(config))
    checks.append(check_remote(config, probe_remote=probe_remote))
    return Report(checks=checks)


def check_audio(config: Streamo, *, probe_device: bool) -> list[Check]:
    if config.recs_input is not None:
        return check_recs_audio(config)
    try:
        device = sounddevice.query_devices(config.device_name, 'input')
    except (sounddevice.PortAudioError, ValueError, OSError) as error:
        return [
            Check(
                name='audio_device',
                status='fail',
                detail=(
                    f'Cannot select input {config.device_name!r} '
                    f'({type(error).__name__})'
                ),
            ),
            Check(
                name='audio_format', status='skipped', detail='No selected input device'
            ),
            Check(
                name='audio_open', status='skipped', detail='No selected input device'
            ),
        ]
    channels = int(device['max_input_channels'])
    detail = (
        f'{device["name"]}: {channels} inputs; '
        f'selected pair {config.channel}-{config.required_channels}'
    )
    if channels < config.required_channels:
        return [
            Check(
                name='audio_device',
                status='fail',
                detail=detail + '; selected pair exceeds available inputs',
            ),
            Check(
                name='audio_format',
                status='skipped',
                detail='Selected pair is unavailable',
            ),
            Check(
                name='audio_open',
                status='skipped',
                detail='Selected pair is unavailable',
            ),
        ]
    checks = [Check(name='audio_device', status='pass', detail=detail)]
    try:
        sounddevice.check_input_settings(
            device=config.device_name,
            channels=config.required_channels,
            samplerate=config.sample_rate,
            dtype='float32',
        )
    except (sounddevice.PortAudioError, ValueError, OSError):
        checks.append(
            Check(
                name='audio_format',
                status='fail',
                detail=(
                    f'Input does not support {config.sample_rate} Hz float32 '
                    f'capture with {config.required_channels} channels'
                ),
            )
        )
        checks.append(
            Check(
                name='audio_open', status='skipped', detail='Audio format check failed'
            )
        )
        return checks
    checks.append(
        Check(
            name='audio_format',
            status='pass',
            detail=(
                f'{config.sample_rate} Hz float32 capture supported; device not opened'
            ),
        )
    )
    if not probe_device:
        checks.append(
            Check(name='audio_open', status='skipped', detail='Requires --probe-device')
        )
    else:
        try:
            capture = sounddevice.InputStream(
                device=config.device_name,
                channels=config.required_channels,
                samplerate=config.sample_rate,
                dtype='float32',
                blocksize=1024,
            )
            capture.close()
        except (sounddevice.PortAudioError, ValueError, OSError) as error:
            checks.append(
                Check(
                    name='audio_open',
                    status='fail',
                    detail=f'Could not open and close input ({type(error).__name__})',
                )
            )
        else:
            checks.append(
                Check(
                    name='audio_open',
                    status='pass',
                    detail='Opened and closed input; signal quality not tested',
                )
            )
    return checks


def forwarding_results(inspection: RecsInspection) -> list[checks.Result]:
    """Describe the inspected pair without subscribing or querying recs again."""
    return [
        checks.Result(
            key=key,
            outcome=checks.Outcome.passed if ok else checks.Outcome.failed,
            detail=detail,
        )
        for key, ok, detail in [
            (
                'enabled',
                inspection.enabled,
                'Forwarding enabled'
                if inspection.enabled
                else 'Enable --forward-audio in recs',
            ),
            (
                'unpaused',
                not inspection.paused,
                'Recording paused' if inspection.paused else 'Recording active',
            ),
            (
                'unmuted',
                not inspection.muted,
                'Input muted' if inspection.muted else 'Input unmuted',
            ),
            (
                'idle',
                inspection.state == 'idle',
                f'Forwarding state: {inspection.state}',
            ),
        ]
    ]


def check_recs_audio(config: Streamo) -> list[Check]:
    assert config.recs_input is not None
    connection = RecsConnection(config.recs_input)
    try:
        inspection = connection.inspect()
        if not connection.private_endpoint():
            return [
                Check(
                    name='recs_input',
                    status='fail',
                    detail='recs control endpoint is writable by other users',
                )
            ]
    except (OSError, ValueError, rpc.RemoteError) as error:
        return [
            Check(
                name='recs_input',
                status='fail',
                detail=(
                    'Cannot inspect the selected recs instance/source '
                    f'({type(error).__name__})'
                ),
            )
        ]
    status: Literal['pass', 'fail', 'warning'] = 'pass'
    detail = (
        f'{inspection.source}: {inspection.sample_rate} Hz, '
        f'channels {config.recs_input.channels}'
    )
    required = ['enabled']
    if not (inspection.paused or inspection.muted) and inspection.state not in {
        'pending',
        'connected',
    }:
        required.append('idle')
    report = checks.Report(results=forwarding_results(inspection), required=required)
    if report.failures:
        failure = report.failures[0]
        status = 'fail'
        detail = (
            failure.detail
            if failure.key == 'enabled'
            else detail + '; source is not available for forwarding'
        )
    elif report.warnings:
        status = 'warning'
        if report.warnings[0].key == 'idle':
            detail += '; source is subscribed, a second client cannot attach'
        else:
            detail += '; recs is intentionally paused or mic-muted'
    return [
        Check(name='recs_input', status=status, detail=detail),
        Check(
            name='audio_open',
            status='skipped',
            detail='recs owns the device; no subscription or hardware probe performed',
        ),
    ]


def check_media(config: Streamo) -> list[Check]:
    checks: list[Check] = []
    if config.streaming_service.encoding.video is None:
        checks.append(Check(name='video', status='skipped', detail='Audio-only output'))
    else:
        assert config.video is not None
        try:
            media = config.validate_movie()
            assert media is not None
        except VideoProbeError as error:
            checks.append(Check(name='video', status='fail', detail=str(error)))
        else:
            checks.append(
                Check(name='video', status='pass', detail=media.model_dump_json())
            )
    if not config.live_overlays or config.streaming_service.encoding.video is None:
        checks.append(
            Check(name='title_card', status='skipped', detail='Overlays disabled')
        )
    else:
        try:
            config.validate_graphics()
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            checks.append(
                Check(
                    name='title_card',
                    status='fail',
                    detail=f'Cannot prepare titles or credits: {error}',
                )
            )
        else:
            checks.append(
                Check(
                    name='title_card', status='pass', detail='Titles and credits ready'
                )
            )
    return checks


def check_encoders(config: Streamo) -> Check:
    encoding = config.streaming_service.encoding
    required = [AUDIO_CODECS[encoding.audio.codec]]
    if encoding.video is not None:
        required.append(VIDEO_CODECS[encoding.video.codec])
    try:
        result = subprocess.run(
            ['ffmpeg', '-hide_banner', '-encoders'],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return Check(
            name='encoders',
            status='fail',
            detail=f'Could not list FFmpeg encoders ({type(error).__name__})',
        )
    available = {p[1] for r in result.stdout.splitlines() if len(p := r.split()) >= 2}
    missing = [e for e in required if e not in available]
    return Check(
        name='encoders',
        status='fail' if missing else 'pass',
        detail='Missing: ' + ', '.join(missing)
        if missing
        else 'Available: ' + ', '.join(required),
    )


def check_storage(config: Streamo) -> Check:
    if config.image_interval == 0 or not config.live_overlays:
        return Check(
            name='image_storage', status='skipped', detail='Participant images disabled'
        )
    failures: list[str] = []
    warnings: list[str] = []
    for index, image_dir in enumerate(config.image_dir):
        if not image_dir.exists():
            if index:
                failures.append(f'{image_dir} does not exist')
                continue
            directory = image_dir
            while not directory.exists() and directory != directory.parent:
                directory = directory.parent
            warnings.append(f'{image_dir} does not exist; checking {directory}')
        else:
            directory = image_dir
        if not directory.is_dir():
            failures.append(f'{directory} is not a directory')
            continue
        try:
            with os.scandir(directory) as entries:
                next(entries, None)
        except OSError as error:
            failures.append(f'{directory}: {type(error).__name__}')
    inbox = config.incoming_image_dir
    directory = inbox
    while not directory.exists() and directory != directory.parent:
        directory = directory.parent
    if not directory.is_dir():
        failures.append(f'{directory} is not a directory')
    else:
        if directory != inbox:
            warnings.append(f'{inbox} does not exist; checking {directory}')
        try:
            with tempfile.TemporaryFile(dir=directory):
                pass
        except OSError as error:
            failures.append(f'{directory}: {type(error).__name__}')
    if failures:
        return Check(name='image_storage', status='fail', detail='; '.join(failures))
    if warnings:
        return Check(name='image_storage', status='warning', detail='; '.join(warnings))
    return Check(
        name='image_storage',
        status='pass',
        detail=f'{len(config.image_dir)} image directories available',
    )


def check_display(config: Streamo) -> list[Check]:
    if not config.local_display or config.streaming_service.encoding.video is None:
        return [
            Check(
                name='local_display',
                status='skipped',
                detail='Local display disabled or audio-only output',
            )
        ]
    checks = [
        Check(
            name='ffplay',
            status='pass' if shutil.which('ffplay') else 'fail',
            detail='FFplay executable lookup',
        )
    ]
    if sys.platform != 'linux':
        checks.append(
            Check(
                name='local_display',
                status='warning',
                detail=(
                    'Automatic HDMI display requires Linux DRM; '
                    'desktop preview is separate'
                ),
            )
        )
    else:
        cards = list(Path('/dev/dri').glob('card*'))
        accessible = any(os.access(p, os.R_OK | os.W_OK) for p in cards)
        checks.append(
            Check(
                name='local_display',
                status='warning' if not accessible else 'pass',
                detail='No accessible DRM card'
                if not accessible
                else 'Accessible DRM card found',
            )
        )
    checks.append(
        Check(
            name='display_playback',
            status='skipped',
            detail=(
                'SDL KMSDRM support, connector state, and playback '
                'require a target display test'
            ),
        )
    )
    return checks


def check_remote(config: Streamo, *, probe_remote: bool) -> Check:
    if not probe_remote:
        return Check(
            name='provider_access',
            status='skipped',
            detail='Requires --probe-remote; no provider contacted',
        )
    try:
        adapter = adapter_for(config.streaming_service)
        if ServiceCapability.HEALTH not in adapter.capabilities:
            return Check(
                name='provider_access',
                status='skipped',
                detail='No provider health probe available for this configuration',
            )
        health = adapter.health()
    except (ValueError, OSError, TwitchApiError) as error:
        return Check(
            name='provider_access',
            status='fail',
            detail=(
                str(error)
                if isinstance(error, TwitchApiError)
                else (
                    f'Provider health probe failed ({type(error).__name__}); '
                    'credential and API details omitted'
                )
            ),
        )
    if health is None or health.state in {'unverified', 'testing'}:
        return Check(
            name='provider_access',
            status='skipped',
            detail=health.detail
            if health is not None and health.detail
            else 'No provider resource available to query',
        )
    return Check(
        name='provider_access',
        status='pass',
        detail=(
            'Provider health query succeeded; '
            'delivery and publish permissions are not verified'
        ),
    )
