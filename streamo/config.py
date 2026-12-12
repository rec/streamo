import sys
import threading
from math import isfinite
from pathlib import Path
from typing import TYPE_CHECKING, Self

from PIL import Image
from pydantic import ConfigDict, Field, PrivateAttr, field_validator, model_validator
from reccy.configuration import units
from reccy.protocol import ipc, rpc
from reccy.reccy import Reccy, ReccyStatus
from reccy.services.spec import load

from .closing import DEFAULT_CREDITS, ClosingCredits, ClosingSequence
from .image_feed import ImageFeed, ImageFeedPoller
from .image_transform import ImageTransform
from .images import image_paths
from .managed import LaunchPermit
from .provider_config import StreamingServiceConfiguration, pixel_resolution
from .providers import GenericServiceAdapter, adapter_for
from .recs_input import RecsInput
from .runtime import HealthWarnings, RuntimeState
from .video_probe import VideoProbe, VideoProbeError, validate_cadence

STREAMO_SERVICE = load(Path(__file__).with_name('service.toml'))

if TYPE_CHECKING:
    from .control import ControlController


class Streamo(Reccy, frozen=True):
    name = 'streamo'
    service_spec = STREAMO_SERVICE
    status_model = ReccyStatus
    rpc_enabled = True

    recs_input: RecsInput | None = None

    device_name: str = 'X18'
    channel: int = Field(
        default=17,
        description='First channel of the stereo input pair, numbered from 1.',
    )
    streaming_service: StreamingServiceConfiguration
    video: Path | None = None
    allow_scaling: bool = False
    title_card: Path | None = None
    closing_credits: ClosingCredits | None = None
    closing_state_path: Path = Field(
        default_factory=lambda: Path.home() / '.local/state/streamo/closing.json'
    )

    sample_rate: units.WholeHertz = 48_000
    overlay_resolution: str = '640x360'
    overlay_frame_rate: units.WholeFramesPerSecond = 10
    title_interval: units.Seconds = 180.0
    title_duration: units.Seconds = 8.0
    title_fade: units.Seconds = 2.0
    local_display: bool = True
    live_overlays: bool = Field(
        default=True,
        description='Enable titles, photos and slate. Requires a restart to change.',
    )
    recover_publish: bool = False
    health_warnings: HealthWarnings = Field(default_factory=HealthWarnings)
    image_dir: list[Path] = Field(default_factory=lambda: [Path('images')])
    image_dir_weights: str | list[int] | None = None
    image_approval_required: bool = False
    image_feed: ImageFeed | None = None
    current_session_image_weight: int = 3
    image_interval: units.Seconds = 0.0
    image_duration: units.Seconds = 20.0
    image_fade: units.Seconds = 12.0
    image_fade_out: units.Seconds = 4.0
    image_transforms: list[ImageTransform] = Field(default_factory=list)
    default_opacity: float = Field(default=0.6, ge=0, le=1, allow_inf_nan=False)
    _controller: 'ControlController | None' = PrivateAttr(default=None)

    def run(self, *, preview: bool = False, permit: LaunchPermit | None = None) -> int:
        from . import control, streamer

        self.validate_media()
        try:
            service_adapter = (
                GenericServiceAdapter(self.streaming_service)
                if preview
                else adapter_for(self.streaming_service)
            )
        except ValueError as error:
            raise StartupError(
                f'Cannot load {self.streaming_service.name} credentials'
            ) from error
        try:
            closing = ClosingSequence(
                self.resolved_closing_credits, self.closing_state_path
            )
        except ValueError as error:
            raise StartupError(
                f'Invalid closing state in {self.closing_state_path}'
            ) from error
        controller = control.ControlController(
            state=RuntimeState(self.health_warnings),
            image_dir=self.incoming_image_dir,
            service=None if preview else service_adapter,
            closing=closing,
        )
        controller.state.configure_service(service_adapter)
        if preview:
            controller.state.capabilities = []
        object.__setattr__(self, '_controller', controller)
        image_feed_poller = (
            None
            if self.image_feed is None
            or not self.live_overlays
            or self.streaming_service.encoding.video is None
            else ImageFeedPoller(self.image_feed, self.incoming_image_dir)
        )
        initial_image_paths = {
            p
            for d in [*self.image_dir, self.incoming_image_dir]
            for p in image_paths(d)
        }
        self.start()
        try:
            if image_feed_poller is not None:
                image_feed_poller.start()
            returncode = streamer.stream(
                self,
                controller,
                service_adapter,
                initial_image_paths=initial_image_paths,
                preview=preview,
                permit=permit,
            )
            if returncode:
                self.publish_error(
                    str(
                        controller.state.snapshot()['last_error']
                        or f'ffmpeg exited with {returncode}'
                    )
                )
            if controller.closing is not None and controller.closing.completed_here:
                controller.stop_requested.wait()
            return returncode
        finally:
            if image_feed_poller is not None:
                image_feed_poller.stop()
            self.close()

    def validate_media(self, *, check_cadence: bool = False) -> None:
        self.validate_movie(check_cadence=check_cadence)
        self.validate_graphics()

    def validate_movie(self, *, check_cadence: bool = False) -> VideoProbe | None:
        if (expected := self.streaming_service.encoding.video) is not None:
            if self.video is None or not self.video.is_file():
                raise VideoProbeError(f'Video file is unavailable: {self.video}')
            media = VideoProbe.read(self.video)
            video = media.video()
            if not self.allow_scaling:
                video.validate_format(self.video, expected)
                if check_cadence:
                    validate_cadence(self.video, video, expected)
            return media
        return None

    def validate_graphics(self) -> None:
        if not self.live_overlays or self.streaming_service.encoding.video is None:
            return
        if sys.platform == 'win32':
            raise ValueError('Windows requires live_overlays = false for video')
        if self.title_card is not None:
            with Image.open(self.title_card) as image:
                image.load()
        if self.resolved_closing_credits is not None:
            from .overlays import render_text

            width, height = (int(v) for v in self.overlay_resolution.split('x'))
            for page in self.resolved_closing_credits.pages:
                if page.image is not None:
                    with Image.open(page.image) as image:
                        image.load()
                else:
                    assert page.text is not None
                    render_text(page.text, (width, height))

    @model_validator(mode='before')
    @classmethod
    def default_streaming_service(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        service = value.get('streaming_service', {})
        if not isinstance(service, dict) or 'service' in service:
            return value
        return {**value, 'streaming_service': {'service': 'twitch', **service}}

    @field_validator('overlay_resolution')
    @classmethod
    def validate_resolution(cls, value: str) -> str:
        width, height = pixel_resolution(value)
        if width > 1920 or height > 1080:
            raise ValueError('overlay_resolution must not exceed 1920x1080')
        return f'{width}x{height}'

    def rpc_response(
        self, request: rpc.Request, cancelled: threading.Event
    ) -> rpc.Result:
        if cancelled.is_set():
            return ipc.Error(type='error', message='request was cancelled')
        if request.command == 'preflight':
            from .preflight import check

            if request.params:
                return ipc.Error(
                    type='error',
                    message=(
                        'RPC preflight accepts no parameters; '
                        'use the CLI for explicit probes'
                    ),
                )
            return check(self).model_dump(mode='json')
        if self._controller is None:
            return ipc.Error(type='error', message='streamO is not running')
        return self._controller.handle_request(request)

    @field_validator('channel', 'sample_rate', 'overlay_frame_rate')
    @classmethod
    def validate_positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError('must be positive')
        return value

    @model_validator(mode='after')
    def validate_audio_input(self) -> Self:
        if (
            self.recs_input is not None
            and {'device_name', 'channel', 'sample_rate'} & self.model_fields_set
        ):
            raise ValueError(
                'recs_input cannot be combined with device_name, channel, or '
                'sample_rate; the input format is negotiated'
            )
        return self

    @model_validator(mode='after')
    def validate_resource_limits(self) -> Self:
        if self.sample_rate > 192_000:
            raise ValueError('sample_rate must not exceed 192000')
        if self.overlay_frame_rate > 60:
            raise ValueError('overlay_frame_rate must not exceed 60')
        return self

    @field_validator('current_session_image_weight')
    @classmethod
    def validate_nonnegative_weight(cls, value: int) -> int:
        if not isfinite(value) or value < 0:
            raise ValueError('must not be negative')
        return value

    @model_validator(mode='after')
    def validate_image_dirs(self) -> Self:
        if not self.image_dir:
            raise ValueError('image_dir must contain at least one directory')
        if len(set(self.image_dir)) != len(self.image_dir):
            raise ValueError('image_dir entries must be distinct')
        if self.incoming_image_dir.resolve() in {p.resolve() for p in self.image_dir}:
            raise ValueError('image_dir must not include the incoming image inbox')
        if self.image_dir_weights is not None:
            weights = parse_image_dir_weights(self.image_dir_weights)
            if not weights:
                raise ValueError('image_dir_weights must contain at least one weight')
            if len(weights) > len(self.image_dir):
                raise ValueError('image_dir_weights must not exceed image_dir')
            if any(w <= 0 for w in weights):
                raise ValueError('image_dir_weights must be positive')
        return self

    @property
    def primary_image_dir(self) -> Path:
        return self.image_dir[0]

    @property
    def incoming_image_dir(self) -> Path:
        return self.primary_image_dir / 'incoming'

    @property
    def resolved_image_dir_weights(self) -> list[int]:
        if self.image_dir_weights is None:
            return list(range(len(self.image_dir), 0, -1))
        weights = parse_image_dir_weights(self.image_dir_weights)
        return weights + [weights[-1]] * (len(self.image_dir) - len(weights))

    @property
    def resolved_image_transforms(self) -> list[ImageTransform]:
        transforms: list[ImageTransform] = []
        for i, t in enumerate(self.image_transforms):
            opacity = t.opacity
            if opacity is None:
                opacity = (
                    0
                    if i in {0, len(self.image_transforms) - 1}
                    else self.default_opacity
                )
            transforms.append(
                ImageTransform(
                    duration=t.duration,
                    offset=t.offset if t.offset is not None else (0, 0),
                    zoom=t.zoom if t.zoom is not None else 1,
                    opacity=opacity,
                    rotation=t.rotation if t.rotation is not None else 0,
                )
            )
        return transforms

    @field_validator(
        'title_interval',
        'title_duration',
        'title_fade',
        'image_interval',
        'image_duration',
        'image_fade',
        'image_fade_out',
    )
    @classmethod
    def validate_nonnegative_time(cls, value: float) -> float:
        if not isfinite(value) or value < 0:
            raise ValueError('must be finite and nonnegative')
        return value

    @model_validator(mode='after')
    def validate_title_card(self) -> Self:
        if not self.live_overlays:
            return self
        if self.title_card is not None and not self.title_card.is_file():
            raise ValueError(f'{self.title_card} does not exist')
        if self.title_interval <= 0:
            raise ValueError('title_interval must be positive')
        if self.title_duration <= 0:
            raise ValueError('title_duration must be positive')
        if self.title_duration >= self.title_interval:
            raise ValueError('title_duration must be shorter than title_interval')
        if self.title_fade * 2 > self.title_duration:
            raise ValueError('title_fade must fit within title_duration')
        return self

    @model_validator(mode='after')
    def validate_image_overlay(self) -> Self:
        if self.image_interval == 0:
            if self.image_feed is not None:
                raise ValueError('image_interval must be positive with an image feed')
            return self
        if self.image_transforms:
            duration = sum(t.duration for t in self.image_transforms)
            if duration <= 0 or duration >= self.image_interval:
                raise ValueError(
                    'image transform duration must be positive and shorter '
                    'than image_interval'
                )
            return self
        if self.image_duration <= 0:
            raise ValueError('image_duration must be positive')
        if self.image_duration >= self.image_interval:
            raise ValueError('image_duration must be shorter than image_interval')
        if self.image_fade + self.image_fade_out > self.image_duration:
            raise ValueError('image fades must fit within image_duration')
        return self

    @model_validator(mode='after')
    def validate_video(self) -> Self:
        if self.streaming_service.encoding.video is not None and self.video is None:
            raise ValueError('video is required for video streaming')
        if self.closing_credits is not None and (
            self.streaming_service.encoding.video is None or not self.live_overlays
        ):
            raise ValueError('closing_credits requires video and live_overlays')
        return self

    @property
    def required_channels(self) -> int:
        return self.channel + 1

    @property
    def resolved_closing_credits(self) -> ClosingCredits | None:
        if self.streaming_service.encoding.video is None or not self.live_overlays:
            return None
        return self.closing_credits or DEFAULT_CREDITS

    model_config = ConfigDict(hide_input_in_errors=True, extra='forbid')


class StartupError(ValueError):
    pass


def parse_image_dir_weights(value: str | list[int]) -> list[int]:
    if isinstance(value, list):
        return value
    try:
        weights = [int(part.strip()) for part in value.split(',')]
    except ValueError as error:
        raise ValueError(
            'image_dir_weights must be comma-separated integers'
        ) from error
    if not weights or any(not part.strip() for part in value.split(',')):
        raise ValueError('image_dir_weights must be comma-separated integers')
    return weights
