import re
import urllib.parse
from datetime import datetime
from math import isfinite
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SecretStr,
    TypeAdapter,
    field_validator,
    model_validator,
)
from reccy.configuration import units


def normalize_ffmpeg_bitrate(value: object) -> object:
    if isinstance(value, str) and re.fullmatch(r'[0-9]+(?:\.[0-9]+)?[kKmM]', value):
        suffix = 'k' if value[-1] in {'k', 'K'} else 'M'
        return f'{value[:-1]}{suffix}bps'
    return value


def pixel_resolution(value: str) -> tuple[int, int]:
    parts = re.split(r'(?<=\d)[xX](?=\d)|\s+[xX×]\s+', value)
    if len(parts) != 2:
        raise ValueError('resolution must contain positive WIDTHxHEIGHT values')
    adapter = TypeAdapter(units.Pixels)
    try:
        width, height = (adapter.validate_python(p) for p in parts)
    except ValueError:
        raise ValueError('resolution must contain positive pixel dimensions') from None
    if width <= 0 or height <= 0:
        raise ValueError('resolution must contain positive pixel dimensions')
    return width, height


class AudioEncoding(BaseModel, frozen=True):
    codec: Literal['aac', 'mp3', 'opus', 'vorbis'] = 'aac'
    bitrate: Annotated[
        units.WholeBitsPerSecond, BeforeValidator(normalize_ffmpeg_bitrate)
    ] = Field(default=160_000, gt=0)
    sample_rate: units.WholeHertz = 48_000
    channels: Literal[1, 2] = 2

    @field_validator('sample_rate')
    @classmethod
    def validate_sample_rate(cls, value: int) -> int:
        if value <= 0:
            raise ValueError('sample_rate must be positive')
        return value

    model_config = ConfigDict(hide_input_in_errors=True, extra='forbid')


class VideoEncoding(BaseModel, frozen=True):
    codec: Literal['h264', 'hevc', 'av1'] = 'h264'
    bitrate: Annotated[
        units.WholeBitsPerSecond, BeforeValidator(normalize_ffmpeg_bitrate)
    ] = Field(default=2_500_000, gt=0)
    resolution: str = '1280x720'
    frame_rate: units.WholeFramesPerSecond = 30
    keyframe_interval: units.Seconds = 2
    pixel_format: str = 'yuv420p'

    @field_validator('resolution')
    @classmethod
    def validate_resolution(cls, value: str) -> str:
        width, height = pixel_resolution(value)
        if width > 3840 or height > 2160:
            raise ValueError('resolution must not exceed 3840x2160')
        return f'{width}x{height}'

    @field_validator('frame_rate')
    @classmethod
    def validate_frame_rate(cls, value: int) -> int:
        if value <= 0:
            raise ValueError('frame_rate must be positive')
        if value > 60:
            raise ValueError('frame_rate must not exceed 60')
        return value

    @field_validator('keyframe_interval')
    @classmethod
    def validate_keyframe_interval(cls, value: float) -> float:
        if not isfinite(value) or value <= 0:
            raise ValueError('keyframe_interval must be positive')
        return value

    model_config = ConfigDict(hide_input_in_errors=True, extra='forbid')


class EncodingProfile(BaseModel, frozen=True):
    container: Literal['flv', 'mpegts', 'ogg', 'mp3', 'adts'] = 'flv'
    audio: AudioEncoding = Field(default_factory=AudioEncoding)
    video: VideoEncoding | None = None

    @model_validator(mode='after')
    def validate_codecs(self) -> Self:
        if self.video is not None and self.container in {'mp3', 'adts', 'ogg'}:
            raise ValueError(f'{self.container} is audio-only for the supported codecs')
        audio_codecs = {
            'adts': {'aac'},
            'flv': {'aac', 'mp3'},
            'mp3': {'mp3'},
            'mpegts': {'aac', 'mp3', 'opus'},
            'ogg': {'opus', 'vorbis'},
        }
        if self.audio.codec not in audio_codecs[self.container]:
            raise ValueError(
                f'{self.audio.codec} is not compatible with the '
                f'{self.container} container'
            )
        return self

    model_config = ConfigDict(hide_input_in_errors=True, extra='forbid')


class RtmpIngest(BaseModel, frozen=True):
    protocol: Literal['rtmp', 'rtmps']
    server_url: str
    stream_key: SecretStr

    @model_validator(mode='after')
    def validate_ingest(self) -> Self:
        require_url_scheme(self.server_url, {self.protocol})
        require_secret(self.stream_key, 'stream_key')
        return self

    model_config = ConfigDict(hide_input_in_errors=True, extra='forbid')


class SrtIngest(BaseModel, frozen=True):
    protocol: Literal['srt']
    url: str
    passphrase: SecretStr | None = None
    latency_ms: units.WholeMilliseconds = 120

    @model_validator(mode='after')
    def validate_ingest(self) -> Self:
        require_url_scheme(self.url, {'srt'})
        if self.passphrase is not None:
            require_secret(self.passphrase, 'passphrase')
        if self.latency_ms <= 0:
            raise ValueError('latency_ms must be positive')
        return self

    model_config = ConfigDict(hide_input_in_errors=True, extra='forbid')


class HlsPushIngest(BaseModel, frozen=True):
    protocol: Literal['hls']
    upload_url: str
    stream_key: SecretStr
    segment_duration: units.Seconds

    @model_validator(mode='after')
    def validate_ingest(self) -> Self:
        require_url_scheme(self.upload_url, {'http', 'https'})
        require_secret(self.stream_key, 'stream_key')
        if '{stream_key}' not in self.upload_url:
            raise ValueError('upload_url must contain {stream_key}')
        if not isfinite(self.segment_duration) or self.segment_duration <= 0:
            raise ValueError('segment_duration must be positive')
        return self

    model_config = ConfigDict(hide_input_in_errors=True, extra='forbid')


class IcecastIngest(BaseModel, frozen=True):
    protocol: Literal['icecast']
    server_url: str
    mountpoint: str
    username: str = 'source'
    password: SecretStr
    tls: bool = False

    @model_validator(mode='after')
    def validate_ingest(self) -> Self:
        require_url_scheme(self.server_url, {'icecast'})
        if not self.mountpoint.startswith('/'):
            raise ValueError('mountpoint must begin with /')
        if not self.username:
            raise ValueError('username is required')
        require_secret(self.password, 'password')
        return self

    model_config = ConfigDict(hide_input_in_errors=True, extra='forbid')


class StreamMetadata(BaseModel, frozen=True):
    title: str | None = None
    description: str | None = None
    category: str | None = Field(
        default=None,
        description='Twitch category name; YouTube or Kick numeric category ID.',
    )
    tags: list[str] = Field(default_factory=list)
    language: str | None = None
    privacy: Literal['public', 'unlisted', 'private'] | None = None
    scheduled_start: datetime | None = None

    model_config = ConfigDict(hide_input_in_errors=True, extra='forbid')


class ServiceContract(BaseModel, frozen=True):
    protocols: list[str]
    video_required: bool


class StreamingService(BaseModel, frozen=True):
    service: str
    name: str
    ingest: (
        Annotated[
            RtmpIngest | SrtIngest | HlsPushIngest | IcecastIngest,
            Field(discriminator='protocol'),
        ]
        | None
    )
    encoding: EncodingProfile
    metadata: StreamMetadata = Field(default_factory=StreamMetadata)

    @model_validator(mode='after')
    def validate_media_contract(self) -> Self:
        if self.ingest is None and self.service not in {'youtube', 'kick'}:
            raise ValueError('ingest is required')
        if isinstance(self.ingest, RtmpIngest) and self.encoding.container != 'flv':
            raise ValueError('RTMP and RTMPS output requires the flv container')
        if isinstance(self.ingest, (SrtIngest, HlsPushIngest)):
            if self.encoding.container != 'mpegts':
                raise ValueError('SRT and HLS output requires the mpegts container')
        if isinstance(self.ingest, IcecastIngest):
            validate_icecast_encoding(self.encoding)
        if (
            self.ingest is not None
            and (contract := SERVICE_CATALOG.get(self.service)) is not None
        ):
            if self.ingest.protocol not in contract.protocols:
                supported = ', '.join(contract.protocols)
                raise ValueError(
                    f'{self.service} requires one of these protocols: {supported}'
                )
            if contract.video_required and self.encoding.video is None:
                raise ValueError(f'{self.service} requires video encoding')
        return self

    model_config = ConfigDict(hide_input_in_errors=True, extra='forbid')


class TwitchService(StreamingService, frozen=True):
    service: Literal['twitch']
    name: str = 'Twitch'
    encoding: EncodingProfile = Field(
        default_factory=lambda: EncodingProfile(video=VideoEncoding())
    )
    client_id: SecretStr | None = None
    access_token: SecretStr | None = None
    broadcaster_id: str | None = None
    sender_id: str | None = None
    moderator_id: str | None = None
    api_url: str = 'https://api.twitch.tv/helix'
    bandwidth_test: bool = False

    @model_validator(mode='before')
    @classmethod
    def default_output(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        result = dict(value)
        if isinstance(ingest := result.get('ingest', {}), dict):
            result['ingest'] = {
                'protocol': 'rtmps',
                'server_url': 'rtmps://live.twitch.tv/app',
                **ingest,
            }
        if isinstance(encoding := result.get('encoding'), dict):
            result['encoding'] = {'video': {}, **encoding}
        return result


class YouTubeService(StreamingService, frozen=True):
    service: Literal['youtube']
    name: str = 'YouTube'
    ingest: (
        Annotated[RtmpIngest | HlsPushIngest, Field(discriminator='protocol')] | None
    ) = None
    credentials: Path | None = None
    stream_id: str | None = None
    broadcast_id: str | None = None
    auto_start: bool = True
    auto_stop: bool = True

    @model_validator(mode='after')
    def validate_youtube(self) -> Self:
        if self.encoding.video is None:
            raise ValueError('youtube requires video encoding')
        if self.credentials is None and self.ingest is None:
            raise ValueError('YouTube requires ingest or credentials')
        if self.credentials is not None and (
            self.stream_id is None or self.broadcast_id is None
        ):
            raise ValueError('YouTube credentials require stream_id and broadcast_id')
        if isinstance(self.ingest, HlsPushIngest):
            if not 1 <= self.ingest.segment_duration <= 4:
                raise ValueError('YouTube HLS segment_duration must be from 1 to 4')
            if self.encoding.audio.codec != 'aac':
                raise ValueError('YouTube HLS requires AAC audio')
            assert self.encoding.video is not None
            if self.encoding.video.codec not in {'h264', 'hevc'}:
                raise ValueError('YouTube HLS requires H.264 or HEVC video')
        return self


class FacebookService(StreamingService, frozen=True):
    service: Literal['facebook']
    name: str = 'Facebook'


class KickService(StreamingService, frozen=True):
    service: Literal['kick']
    name: str = 'Kick'
    ingest: RtmpIngest | None = None
    credentials: Path | None = None
    channel: str | None = Field(
        default=None, description='Kick channel slug, not an audio channel number.'
    )
    api_url: str = 'https://api.kick.com/public/v1'

    @model_validator(mode='after')
    def validate_kick(self) -> Self:
        if self.encoding.video is None:
            raise ValueError('kick requires video encoding')
        if self.credentials is None and self.ingest is None:
            raise ValueError('Kick requires ingest or credentials')
        if self.credentials is not None and self.channel is None:
            raise ValueError('Kick credentials require channel')
        return self


class VimeoService(StreamingService, frozen=True):
    service: Literal['vimeo']
    name: str = 'Vimeo'


class LinkedInService(StreamingService, frozen=True):
    service: Literal['linkedin']
    name: str = 'LinkedIn'


class IcecastService(StreamingService, frozen=True):
    service: Literal['icecast']
    name: str = 'Icecast'


class CustomService(StreamingService, frozen=True):
    service: Literal['custom']
    name: str = 'Custom'


type StreamingServiceConfiguration = Annotated[
    TwitchService
    | YouTubeService
    | FacebookService
    | KickService
    | VimeoService
    | LinkedInService
    | IcecastService
    | CustomService,
    Field(discriminator='service'),
]


def validate_icecast_encoding(encoding: EncodingProfile) -> None:
    if encoding.video is not None:
        raise ValueError('Icecast output must be audio-only')
    containers = {
        'aac': {'adts'},
        'mp3': {'mp3'},
        'opus': {'ogg'},
        'vorbis': {'ogg'},
    }
    if encoding.container not in containers[encoding.audio.codec]:
        raise ValueError(
            f'{encoding.audio.codec} is not compatible with the '
            f'{encoding.container} container'
        )


def require_secret(value: SecretStr, name: str) -> None:
    if not value.get_secret_value():
        raise ValueError(f'{name} is required')


def require_url_scheme(url: str, schemes: set[str]) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in schemes or not parsed.hostname:
        expected = ' or '.join(sorted(schemes))
        raise ValueError(f'URL must use {expected} and include a host')


SERVICE_CATALOG = {
    'twitch': ServiceContract(protocols=['rtmp', 'rtmps'], video_required=True),
    'youtube': ServiceContract(protocols=['rtmp', 'rtmps', 'hls'], video_required=True),
    'facebook': ServiceContract(protocols=['rtmp', 'rtmps'], video_required=True),
    'kick': ServiceContract(protocols=['rtmps'], video_required=True),
    'vimeo': ServiceContract(protocols=['rtmp', 'rtmps', 'srt'], video_required=True),
    'linkedin': ServiceContract(protocols=['rtmp', 'rtmps'], video_required=True),
    'icecast': ServiceContract(protocols=['icecast'], video_required=False),
}
