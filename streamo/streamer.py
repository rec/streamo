import errno
import os
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import quote, quote_plus, unquote, unquote_plus

from pydantic import SecretStr
from reccy.runtime import process
from reccy.runtime.logging import get_logger
from reccy.runtime.retry import RetryPolicy, RetrySchedule

from .audio import AudioCapture
from .closing import ClosingFrameError
from .composition import (
    LOCAL_DISPLAY_URL,
    ffmpeg_command,
    local_display_output,
)
from .config import Streamo
from .control import ControlController, HealthPoller
from .ffmpeg_progress import update_progress
from .managed import LaunchPermit, ManagedLaunchError, read_launch_permit
from .network import check_internet_connection, twitch_ingest_failure
from .overlays import LiveOverlays, write_overlay_frames
from .provider_config import StreamingServiceConfiguration
from .providers import FfmpegOutput, StreamingServiceAdapter, tee_escape
from .recs_input import OUTAGE_SECONDS, AudioFormatChanged, RecsAudio, RecsInputLost
from .runtime import RuntimeState
from .twitch_api import TwitchApiError
from .twitch_transport import STARTUP_SECONDS, TwitchTransport

LOGGER = get_logger(__name__)
DRM_STATUS_ROOT = Path('/sys/class/drm')
DISPLAY_POLL_INTERVAL = 1.0
PLAYER_SHUTDOWN_TIMEOUT = 5.0


class LocalDisplayController:
    def __init__(
        self, state: RuntimeState, status_root: Path = DRM_STATUS_ROOT
    ) -> None:
        self.state = state
        self.status_root = status_root
        self.connected = False
        self.error: str | None = None
        self.player: subprocess.Popen[bytes] | None = None
        self.retiring: subprocess.Popen[bytes] | None = None
        self.kill_at = 0.0
        self.retry = RetrySchedule(RetryPolicy(delay=5), clock=time.monotonic)
        self.player_output: process.OutputTail | None = None

    def update(self) -> None:
        if self.retiring is not None:
            if self.retiring.poll() is not None:
                self.retiring = None
            elif time.monotonic() >= self.kill_at:
                self.retiring.kill()
        if self.player is not None and self.player.poll() is not None:
            LOGGER.warning(
                'Local display player exited: %s',
                self.player_output.text() if self.player_output else '',
            )
            self.player = None
            self.error = 'Local display player exited'
            self.retry.failed()
        connected = drm_connected(self.status_root)
        if connected != self.connected:
            self.retry.reset()
        self.connected = connected
        if connected and self.retiring is None:
            self.start_player()
        elif not connected:
            if self.player is not None:
                self.retiring, self.player = self.player, None
                self.retiring.terminate()
                self.kill_at = time.monotonic() + PLAYER_SHUTDOWN_TIMEOUT
            self.error = None
        self.state.set_local_display(
            requested=True,
            connected=self.connected,
            playing=self.player is not None,
            error=self.error,
        )

    def close(self) -> None:
        self.connected = False
        for player in (self.player, self.retiring):
            if player is not None:
                process.terminate(player)
        self.player = self.retiring = None
        self.retry.cancel()
        self.state.set_local_display(
            requested=True, connected=False, playing=False, error=self.error
        )

    def start_player(self) -> None:
        if self.player is not None or not self.retry.begin_attempt():
            return
        try:
            self.player = subprocess.Popen(
                local_ffplay_command(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                env={**os.environ, 'SDL_VIDEODRIVER': 'KMSDRM'},
            )
            self.player_output = process.capture_stderr(self.player)
            self.error = None
        except OSError as error:
            LOGGER.error('Could not start local display player: %s', error)
            self.error = (
                f'Could not start local display player ({type(error).__name__})'
            )
            self.retry.failed()


def stream(
    config: Streamo,
    controller: ControlController,
    service: StreamingServiceAdapter,
    *,
    initial_image_paths: set[Path],
    preview: bool = False,
    permit: LaunchPermit | None = None,
) -> int:
    state = controller.state
    managed = permit is not None
    recover = config.recover_publish and not preview and not managed
    retry: RetrySchedule | None = None
    state.set_publish_requested(not preview)
    display_requested = (
        not preview
        and config.local_display
        and config.streaming_service.encoding.video is not None
    )
    state.set_local_display(
        requested=display_requested,
        connected=False,
        playing=False,
        error='Automatic local display requires Linux DRM'
        if display_requested and sys.platform != 'linux'
        else None,
    )
    try:
        if managed and (config.recs_input is None or not config.recs_input.daemon):
            raise ManagedLaunchError(
                'Managed publishing requires audio from the recs daemon'
            )
        with ExitStack() as resources:
            producer = (
                LiveOverlays(config, initial_image_paths, controller.closing)
                if config.streaming_service.encoding.video is not None
                and config.live_overlays
                else None
            )
            controller.overlays = producer
            output = None
            recs_audio = (
                None
                if config.recs_input is None
                else RecsAudio(
                    config.recs_input,
                    config.streaming_service.encoding.audio.sample_rate,
                    None,
                    state,
                    controller.closing,
                )
            )
            audio = (
                AudioCapture(
                    config.device_name,
                    config.channel,
                    config.sample_rate,
                    None,
                    state,
                    controller.closing,
                )
                if recs_audio is None
                else recs_audio
            )
            resources.callback(audio.close_capture)
            if recs_audio is not None:
                recs_audio.receiver.start()
            if not preview:
                if recs_audio is not None and not wait_for_recs_audio(
                    recs_audio, controller
                ):
                    return 0
                if permit is not None and read_launch_permit() != permit:
                    raise ManagedLaunchError('Managed publishing authorization changed')
                prepared = service.prepare(config.streaming_service.metadata)
                state.configure_service(service)
                output = local_display_output(config, prepared)
            preview_process = None
            if preview:
                preview_process = subprocess.Popen(
                    ffplay_command(), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL
                )
                resources.callback(process.terminate, preview_process)
                if preview_process.stdin is not None:
                    resources.callback(preview_process.stdin.close)
            local_display = None
            if (
                not preview
                and config.local_display
                and config.streaming_service.encoding.video
                and sys.platform == 'linux'
            ):
                local_display = LocalDisplayController(state)
                resources.callback(local_display.close)
            failures = 0
            while not controller.stop_requested.is_set():
                if (
                    not preview
                    and recs_audio is not None
                    and not wait_for_recs_audio(recs_audio, controller)
                ):
                    return 0
                # The irregular delay sequence is streamO policy, not exponential
                # backoff. Each attempt gets a schedule for its failure's wait.
                retry = RetrySchedule(
                    RetryPolicy(
                        delay=RETRY_DELAYS[min(failures, len(RETRY_DELAYS) - 1)]
                    ),
                    clock=time.monotonic,
                )
                retry.begin_attempt()
                state.begin_encoder_attempt()
                if permit is not None and read_launch_permit() != permit:
                    raise ManagedLaunchError('Managed publishing authorization changed')
                try:
                    returncode, stopped = run_attempt(
                        config,
                        controller,
                        service,
                        audio,
                        producer,
                        output,
                        preview_process,
                        local_display,
                        permit,
                    )
                except AudioFormatChanged:
                    if managed:
                        state.publish_failed('recs audio format changed', None)
                        return 1
                    # The old encoder was closed by run_attempt's ExitStack. Do
                    # not apply publish-failure backoff to an input format change.
                    continue
                except EncoderLaunchError as error:
                    returncode, stopped = 1, False
                    message = f'Could not launch FFmpeg (errno {error.errno})'
                    if controller.closing is not None:
                        controller.closing.fail(message)
                    if not recover or error.errno not in RETRYABLE_LAUNCH_ERRORS:
                        state.publish_failed(message, None)
                        return returncode
                else:
                    if stopped:
                        return 0
                    message = (
                        state.snapshot()['publish_error'] if returncode else None
                    ) or f'FFmpeg exited with {returncode}'
                    assert isinstance(message, str)
                    if controller.closing is not None and controller.closing.fail(
                        message
                    ):
                        state.publish_failed(message, None)
                        return returncode or 1
                    if not recover:
                        if returncode or managed:
                            state.publish_failed(message, None)
                        return returncode or int(managed)
                if state.output_is_stable():
                    failures = 0
                    # Stable output completes the old recovery cycle. Treat its
                    # eventual failure as the first failure of a fresh cycle.
                    retry.reset()
                    retry = RetrySchedule(RetryPolicy(delay=1), clock=time.monotonic)
                    retry.begin_attempt()
                retry.failed()
                failures += 1
                state.publish_failed(message, retry.seconds_until_attempt())
                while (
                    delay := retry.seconds_until_attempt()
                ) is not None and delay > 0:
                    if controller.stop_requested.is_set():
                        return 0
                    audio.update()
                    state.evaluate_warnings()
                    time.sleep(min(0.01, delay))
            return 0
    except KeyboardInterrupt:
        return 0
    except (OSError, RuntimeError, ValueError, TwitchApiError) as error:
        message = (
            str(error)
            if isinstance(
                error,
                (
                    ClosingFrameError,
                    ManagedLaunchError,
                    OverlayWorkerError,
                    RecsInputLost,
                    TwitchApiError,
                ),
            )
            else f'Stream failed ({type(error).__name__})'
        )
        state.publish_failed(message, None)
        return 1
    finally:
        if controller.closing is not None:
            controller.closing.fail(
                'Broadcast stopped before closing credits completed'
            )
        if retry is not None:
            retry.cancel()
        state.set_publish_requested(False)
        state.evaluate_warnings()
        if state.snapshot()['state'] != 'failed':
            state.set_state('stopped')


class EncoderLaunchError(OSError):
    pass


class OverlayWorkerError(RuntimeError):
    pass


def run_attempt(
    config: Streamo,
    controller: ControlController,
    service: StreamingServiceAdapter,
    audio: AudioCapture | RecsAudio,
    producer: LiveOverlays | None,
    output: FfmpegOutput | None,
    preview_process: subprocess.Popen[bytes] | None,
    local_display: LocalDisplayController | None,
    permit: LaunchPermit | None = None,
) -> tuple[int, bool]:
    state = controller.state
    with ExitStack() as resources:
        image_input = None
        image_stream = None
        if producer is not None:
            read_fd, write_fd = os.pipe()
            image_input = resources.enter_context(os.fdopen(read_fd, 'rb'))
            image_stream = os.fdopen(write_fd, 'wb', buffering=0)
            producer.begin_attempt()
            resources.callback(image_stream.close)
        command = ffmpeg_command(
            config,
            output=output,
            image_pipe=None if image_input is None else image_input.fileno(),
            preview=preview_process is not None,
            input_sample_rate=audio.sample_rate,
        )
        try:
            ffmpeg = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=preview_process.stdin if preview_process else subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                pass_fds=() if image_input is None else (image_input.fileno(),),
                bufsize=0,
                # FFmpeg can pause PCM reads during ingest startup and video
                # processing. At 48 kHz this bounds the pipe to 2.73 s of audio.
                pipesize=1024 * 1024 if sys.platform == 'linux' else -1,
            )
        except OSError as error:
            raise EncoderLaunchError(error.errno, 'Could not launch FFmpeg') from None
        threads: list[threading.Thread] = []
        resources.callback(close_encoder, ffmpeg, threads, controller)
        assert ffmpeg.stdin is not None
        audio.attach_output(ffmpeg.stdin)
        resources.callback(audio.attach_output, None)
        image_thread = None
        pipe_closed = threading.Event()
        pipe_deadline = None
        if image_stream is not None and producer is not None:
            image_thread = threading.Thread(
                target=write_overlay_frames,
                args=(image_stream, producer, pipe_closed),
                name='streamOImageFrames',
                daemon=True,
            )
            image_thread.start()
            threads.append(image_thread)
        if (
            preview_process is not None
            and preview_process.stdin is not None
            and config.recs_input is None
        ):
            # recs can change native rate. Keep the parent's preview pipe open
            # across encoder replacement; stream() closes it on final shutdown.
            preview_process.stdin.close()
        if image_input is not None:
            image_input.close()
        tail = process.OutputTail()
        if ffmpeg.stderr is not None:
            reader = threading.Thread(
                target=read_encoder_output,
                args=(ffmpeg, tail, controller, output, service.service),
                name='streamOEncoderOutput',
                daemon=True,
            )
            reader.start()
            threads.append(reader)
        state.set_ffmpeg(alive=True)
        health = None
        next_display_poll = 0.0
        next_permit_check = 0.0
        transport = None
        startup_timeout = (
            permit.startup_timeout
            if permit and permit.startup_timeout
            else STARTUP_SECONDS
        )
        if (
            sys.platform == 'linux'
            and service.service.service == 'twitch'
            and output is not None
        ):
            transport_options = (
                {'startup_timeout': permit.startup_timeout, 'disconnect_timeout': 0.0}
                if permit is not None
                else {}
            )
            transport = TwitchTransport(
                ffmpeg.pid,
                output.destinations[0].url,
                time.monotonic(),
                **transport_options,
            )
        while ffmpeg.poll() is None:
            if controller.stop_requested.is_set() or (
                preview_process is not None and preview_process.poll() is not None
            ):
                state.set_state('stopping')
                return 0, True
            if image_thread is not None and not image_thread.is_alive():
                if pipe_deadline is None:
                    pipe_deadline = time.monotonic() + 1
                if not pipe_closed.is_set() or time.monotonic() >= pipe_deadline:
                    raise OverlayWorkerError(
                        'Overlay worker stopped while FFmpeg is alive'
                    )
            if controller.closing is not None and controller.closing.tick():
                state.set_state('stopping')
                resources.close()
                controller.closing.complete()
                return 0, True
            now = time.monotonic()
            if (
                permit is not None
                and transport is not None
                and not transport.connected
                and now >= next_permit_check
            ):
                next_permit_check = now + 0.1
                try:
                    authorized = read_launch_permit() == permit
                except ManagedLaunchError:
                    authorized = False
                if not authorized:
                    state.set_state('stopping')
                    return 0, True
            failure = transport.failure(now) if transport is not None else None
            if output is not None and (
                failure := failure or state.output_timeout(now, startup_timeout)
            ):
                resources.close()
                if service.service.service == 'twitch':
                    failure = f'{failure}. {check_internet_connection()}'
                state.publish_failed(failure, None)
                return 1, False
            if (
                health is None
                and state.health_enabled
                and state.progress_updated is not None
            ):
                health = HealthPoller(service, state)
                health.start()
                resources.callback(health.close)
            audio.update()
            state.evaluate_warnings()
            if local_display is not None and now >= next_display_poll:
                local_display.update()
                next_display_poll = now + DISPLAY_POLL_INTERVAL
            time.sleep(0.01)
        returncode = ffmpeg.wait()
        for thread in threads:
            thread.join(timeout=5)
        if returncode:
            diagnostics = tail.text()
            if output is not None:
                command = redacted_ffmpeg_command(command, output)
                diagnostics = redacted_ffmpeg_stderr(
                    diagnostics, output, service.service
                )
            process.report_failed_command(command, None, diagnostics)
            message = (
                twitch_ingest_failure(diagnostics)
                if service.service.service == 'twitch'
                else None
            )
            state.publish_failed(message or f'FFmpeg exited with {returncode}', None)
        return returncode, False


def read_encoder_output(
    ffmpeg: subprocess.Popen[bytes],
    tail: process.OutputTail,
    controller: ControlController,
    output: FfmpegOutput | None,
    service: StreamingServiceConfiguration,
) -> None:
    assert ffmpeg.stderr is not None
    for line in ffmpeg.stderr:
        text = line.decode(errors='replace')
        tail.append(text)
        update_progress(controller.state, text)
        if output is not None:
            text = redacted_ffmpeg_stderr(text, output, service)
        if text := text.rstrip('\r\n'):
            LOGGER.info('FFmpeg: %s', text)


def close_encoder(
    ffmpeg: subprocess.Popen[bytes],
    threads: list[threading.Thread],
    controller: ControlController,
) -> None:
    try:
        process.terminate(ffmpeg)
    finally:
        for thread in threads:
            thread.join(timeout=5)
        for pipe in (ffmpeg.stdin, ffmpeg.stderr):
            if pipe is not None:
                pipe.close()
        controller.state.set_ffmpeg(alive=False, returncode=ffmpeg.returncode)
        if controller.overlays is not None:
            controller.overlays.begin_attempt()


def wait_for_recs_audio(audio: RecsAudio, controller: ControlController) -> bool:
    deadline = time.monotonic() + OUTAGE_SECONDS
    while not controller.stop_requested.is_set():
        if time.monotonic() >= deadline:
            raise RecsInputLost('No fresh recs audio arrived before publishing')
        audio.update()
        if audio.has_fresh_input():
            return not controller.stop_requested.is_set()
        time.sleep(0.01)
    return False


def ffplay_command() -> list[str]:
    return [
        'ffplay',
        '-hide_banner',
        '-loglevel',
        'warning',
        '-autoexit',
        '-f',
        'nut',
        'pipe:0',
    ]


def local_ffplay_command() -> list[str]:
    return [
        'ffplay',
        '-hide_banner',
        '-loglevel',
        'warning',
        '-fflags',
        'nobuffer',
        '-flags',
        'low_delay',
        '-framedrop',
        '-fs',
        '-an',
        '-f',
        'mpegts',
        LOCAL_DISPLAY_URL,
    ]


def drm_connected(status_root: Path) -> bool:
    for status_path in status_root.glob('*/status'):
        try:
            if status_path.read_text().strip() == 'connected':
                return True
        except OSError:
            continue
    return False


def redacted_ffmpeg_command(command: list[str], output: FfmpegOutput) -> list[str]:
    return command[: -len(output.arguments)] + output.redacted_arguments()


def redacted_ffmpeg_stderr(
    text: str, output: FfmpegOutput, service: StreamingServiceConfiguration
) -> str:
    sensitive = {d.url for d in output.destinations if d.secret_url}
    if service.ingest is not None:
        sensitive.update(
            v.get_secret_value()
            for v in service.ingest.model_dump().values()
            if isinstance(v, SecretStr) and v.get_secret_value()
        )
    variants = {
        v
        for s in sensitive
        for v in (s, unquote(s), unquote_plus(s), quote(s, safe=''), quote_plus(s))
        if v
    }
    variants.update(tee_escape(v) for v in list(variants))
    for value in sorted(variants, key=len, reverse=True):
        text = text.replace(value, '[REDACTED]')
    return text


RETRY_DELAYS = (1, 2, 5, 10, 30)
RETRYABLE_LAUNCH_ERRORS = {
    errno.EAGAIN,
    errno.ENOMEM,
    errno.EMFILE,
    errno.ENFILE,
    errno.ETXTBSY,
}
