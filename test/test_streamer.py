from io import BytesIO
from pathlib import Path
from unittest import mock
from urllib.parse import quote, quote_plus, unquote_plus

import pytest

from streamo import composition, provider_config, providers, streamer
from streamo.closing import DEFAULT_CREDITS, ClosingSequence
from streamo.composition import (
    LOCAL_DISPLAY_URL,
    ffmpeg_command,
)
from streamo.config import Streamo
from streamo.control import ControlController
from streamo.managed import LaunchPermit
from streamo.provider_config import (
    AudioEncoding,
    EncodingProfile,
    IcecastIngest,
    IcecastService,
    RtmpIngest,
    TwitchService,
    VideoEncoding,
)
from streamo.providers import ingest_output
from streamo.recs_input import RecsInput
from streamo.runtime import RuntimeState
from streamo.streamer import (
    LocalDisplayController,
    OverlayWorkerError,
    drm_connected,
    ffplay_command,
    local_ffplay_command,
    redacted_ffmpeg_command,
)


@pytest.fixture(autouse=True)
def local_video(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'visual-bed.mp4').write_bytes(b'video supplied to mocked FFmpeg')


def _config() -> Streamo:
    return Streamo(
        live_overlays=False,
        device_name='X18',
        channel=2,
        video=Path('visual-bed.mp4'),
        streaming_service=TwitchService(
            service='twitch',
            ingest=RtmpIngest(
                protocol='rtmps',
                server_url='rtmps://live.twitch.tv/app',
                stream_key='key',
            ),
            encoding=EncodingProfile(
                container='flv',
                audio=AudioEncoding(
                    codec='aac', bitrate='160k', sample_rate=48_000, channels=2
                ),
                video=VideoEncoding(
                    codec='h264',
                    bitrate='150k',
                    resolution='640x360',
                    frame_rate=10,
                    keyframe_interval=2,
                ),
            ),
        ),
    )


def test_stream_passes_the_original_movie_to_the_encoder() -> None:
    config = _config().model_copy(update={'local_display': False})
    controller = ControlController(RuntimeState())
    service = providers.GenericServiceAdapter(config.streaming_service)
    with (
        mock.patch.object(streamer, 'AudioCapture'),
        mock.patch.object(streamer, 'run_attempt', return_value=(0, True)) as attempt,
    ):
        assert (
            streamer.stream(config, controller, service, initial_image_paths=set()) == 0
        )

    encoder_config = attempt.call_args.args[0]
    assert 'visual-bed.mp4' in ffmpeg_command(encoder_config)


@pytest.mark.parametrize('format_changed', [False, True])
def test_managed_publisher_leaves_encoder_recovery_to_showco(
    format_changed: bool,
) -> None:
    config = _config().model_copy(
        update={
            'recover_publish': True,
            'local_display': False,
            'recs_input': RecsInput(
                daemon=True,
                source='X18',
                channels=[17, 18],
            ),
        }
    )
    controller = ControlController(RuntimeState())
    service = providers.GenericServiceAdapter(config.streaming_service)
    permit = LaunchPermit(config_sha256='0' * 64, expires_at=100)
    with (
        mock.patch.object(streamer, 'RecsAudio'),
        mock.patch.object(streamer, 'wait_for_recs_audio', return_value=True),
        mock.patch.object(streamer, 'read_launch_permit', return_value=permit),
        mock.patch.object(streamer, 'run_attempt', return_value=(0, False)) as attempt,
    ):
        if format_changed:
            attempt.side_effect = streamer.AudioFormatChanged
        assert (
            streamer.stream(
                config, controller, service, initial_image_paths=set(), permit=permit
            )
            == 1
        )
    attempt.assert_called_once()
    assert controller.state.snapshot()['state'] == 'failed'


def test_managed_publisher_stays_off_if_permission_is_revoked() -> None:
    config = _config().model_copy(
        update={
            'recs_input': RecsInput(daemon=True, source='X18', channels=[17, 18]),
        }
    )
    controller = ControlController(RuntimeState())
    service = mock.Mock()
    permit = LaunchPermit(config_sha256='0' * 64, expires_at=100)
    with (
        mock.patch.object(streamer, 'RecsAudio'),
        mock.patch.object(streamer, 'wait_for_recs_audio', return_value=True),
        mock.patch.object(
            streamer, 'read_launch_permit', side_effect=ValueError('Revoked')
        ),
        mock.patch.object(streamer, 'run_attempt') as attempt,
    ):
        assert (
            streamer.stream(
                config, controller, service, initial_image_paths=set(), permit=permit
            )
            == 1
        )
    service.prepare.assert_not_called()
    attempt.assert_not_called()


def test_ffmpeg_command_streams_audio_pipe_and_video_loop() -> None:
    command = ffmpeg_command(_config())

    assert command[:9] == [
        'ffmpeg',
        '-hide_banner',
        '-loglevel',
        'warning',
        '-nostats',
        '-progress',
        'pipe:2',
        '-f',
        'f32le',
    ]
    assert command[9:13] == [
        '-ar',
        '48000',
        '-ac',
        '2',
    ]
    assert command[13:19] == [
        '-probesize',
        '32',
        '-analyzeduration',
        '1',
        '-i',
        'pipe:0',
    ]
    assert 'visual-bed.mp4' in command
    assert '-stream_loop' in command

    assert '-filter_complex' not in command
    assert command[-3:-1] == ['-f', 'tee']
    assert command[-1] == (
        '[f=flv]rtmps\\://live.twitch.tv/app/key|'
        '[f=mpegts]udp\\://127.0.0.1\\:23000?pkt_size=1316'
    )
    assert command.count('-c:v') == 1


def test_overlay_preserves_encoded_base_resolution_and_frame_rate() -> None:
    config = _config()
    service = config.streaming_service.model_copy(
        update={
            'encoding': config.streaming_service.encoding.model_copy(
                update={
                    'video': VideoEncoding(
                        codec='h264',
                        bitrate='2500k',
                        resolution='1920x1080',
                        frame_rate=30,
                        keyframe_interval=2,
                    ),
                }
            ),
        }
    )
    config = config.model_copy(
        update={'streaming_service': service, 'allow_scaling': True}
    )
    graph = composition.overlay_filter(config)
    assert '[1:v:0]scale=1920:1080,fps=30' in graph
    command = ffmpeg_command(
        config.model_copy(update={'live_overlays': True}), image_pipe=7
    )
    assert command[command.index('-r') + 1] == '30'
    assert command[command.index('-s') + 1] == '1920x1080'


def test_ffmpeg_command_can_disable_local_display() -> None:
    command = ffmpeg_command(_config().model_copy(update={'local_display': False}))

    assert command[-3:] == ['-f', 'flv', 'rtmps://live.twitch.tv/app/key']


def test_live_overlay_input_uses_output_resolution() -> None:
    config = _config().model_copy(
        update={'live_overlays': True, 'overlay_resolution': '1280x720'}
    )
    command = ffmpeg_command(config, image_pipe=7)
    assert command[command.index('-video_size') + 1] == '640x360'
    assert 'pipe:7' in command
    assert '[base][live]overlay=0:0' in command[command.index('-filter_complex') + 1]
    assert 'scale=' not in command[command.index('-filter_complex') + 1]
    assert 'fps=' not in command[command.index('-filter_complex') + 1]
    assert '-s' not in command
    assert '-r' not in command
    assert command[command.index('-fps_mode') + 1] == 'passthrough'
    with pytest.raises(ValueError, match='overlay pipe'):
        ffmpeg_command(config)


def test_disabled_overlays_omit_title_and_photo_inputs(tmp_path: Path) -> None:
    config = _config().model_copy(
        update={'title_card': tmp_path / 'title.png', 'image_interval': 60}
    )
    command = ffmpeg_command(config)
    assert '-filter_complex' not in command
    assert 'rawvideo' not in command
    assert str(config.title_card) not in command


def test_ffmpeg_command_previews_nut_on_stdout() -> None:
    command = ffmpeg_command(_config(), preview=True)

    assert command[-3:] == ['-f', 'nut', 'pipe:1']
    assert ffplay_command()[-3:] == ['-f', 'nut', 'pipe:0']
    assert 'tee' not in command


def test_ffmpeg_command_omits_video_for_icecast() -> None:
    config = Streamo(
        device_name='X18',
        channel=2,
        streaming_service=IcecastService(
            service='icecast',
            ingest=IcecastIngest(
                protocol='icecast',
                server_url='icecast://radio.example.test:8000',
                mountpoint='/live',
                password='secret',
            ),
            encoding=EncodingProfile(
                container='mp3',
                audio=AudioEncoding(
                    codec='mp3', bitrate='160k', sample_rate=48_000, channels=2
                ),
            ),
        ),
    )

    command = ffmpeg_command(config)

    assert config.video is None
    assert '-c:v' not in command
    assert '-map' in command
    assert '0:a:0' in command
    assert 'icecast://source:secret@radio.example.test:8000/live' == command[-1]


def test_process_diagnostic_command_redacts_output_secret() -> None:
    config = _config()
    output = ingest_output(config.streaming_service)

    local_output = composition.local_display_output(config, output)
    command = redacted_ffmpeg_command(
        ffmpeg_command(config, output=local_output), local_output
    )

    assert 'key' not in ' '.join(command)
    assert '[REDACTED]' in command[-1]
    assert 'udp\\://127.0.0.1\\:23000?pkt_size=1316' in command[-1]


def test_encoder_output_reaches_reccy_log_without_ingest_secret(
    caplog: pytest.LogCaptureFixture,
) -> None:
    config = _config()
    output = ingest_output(config.streaming_service)
    controller = ControlController(RuntimeState())
    ffmpeg = mock.Mock(
        stderr=BytesIO(
            (
                f'Could not write to {output.destinations[0].url}\n'
                'bitrate= 250.5kbits/s\n'
            ).encode()
        )
    )

    with caplog.at_level('INFO'):
        streamer.read_encoder_output(
            ffmpeg,
            streamer.process.OutputTail(),
            controller,
            output,
            config.streaming_service,
        )

    assert 'FFmpeg: Could not write to [REDACTED]' in caplog.text
    assert output.destinations[0].url not in caplog.text
    assert 'FFmpeg: bitrate= 250.5kbits/s' in caplog.text
    assert controller.state.snapshot()['output_bitrate_kbps'] == 250.5


def test_preview_is_cleaned_up_when_command_building_fails() -> None:
    player = mock.Mock()
    controller = ControlController(RuntimeState())
    with (
        mock.patch.object(streamer.subprocess, 'Popen', return_value=player),
        mock.patch.object(streamer, 'ffmpeg_command', side_effect=ValueError('bad')),
        mock.patch.object(streamer.process, 'terminate') as terminate,
    ):
        result = streamer.stream(
            _config(),
            controller,
            mock.Mock(),
            initial_image_paths=set(),
            preview=True,
        )
    assert result == 1
    assert controller.state.snapshot()['state'] == 'failed'
    terminate.assert_called_once_with(player)
    player.stdin.close.assert_called_once()


def test_service_preparation_failure_records_incident() -> None:
    service = mock.Mock()
    service.prepare.side_effect = ValueError('bad preparation')
    controller = ControlController(RuntimeState())
    result = streamer.stream(
        _config(),
        controller,
        service,
        initial_image_paths=set(),
    )
    assert result == 1
    assert controller.state.snapshot()['state'] == 'failed'
    assert controller.state.events_since(0)['events']


@pytest.mark.parametrize('stop', [False, True])
def test_closing_stays_black_until_encoder_cleanup(tmp_path: Path, stop: bool) -> None:
    closing = ClosingSequence(DEFAULT_CREDITS, tmp_path / 'closing.json')
    controller = ControlController(RuntimeState(), closing=closing)
    closing.start('show', now=100)
    closing.black_written.set()
    if stop:
        controller.stop_requested.set()
    encoder = mock.Mock(stdin=mock.Mock(), stderr=None)
    encoder.poll.return_value = None
    phases = []
    with (
        mock.patch.object(streamer.time, 'monotonic', return_value=109),
        mock.patch.object(streamer.subprocess, 'Popen', return_value=encoder),
        mock.patch.object(
            streamer,
            'close_encoder',
            side_effect=lambda *args: phases.append(closing.snapshot()['phase']),
        ),
    ):
        assert streamer.run_attempt(
            _config(), controller, mock.Mock(), mock.Mock(), None, None, None, None
        ) == (0, True)
    assert phases == ['black']
    assert closing.completed_here is not stop


def test_broken_overlay_pipe_preserves_encoder_failure() -> None:
    config = _config().model_copy(update={'live_overlays': True})
    controller = ControlController(RuntimeState())
    ffmpeg = mock.Mock(stdin=mock.Mock(), stderr=None)
    ffmpeg.poll.side_effect = [None, 1]
    ffmpeg.wait.return_value = 1
    producer = streamer.LiveOverlays(config, set())
    producer.frame = mock.Mock(side_effect=BrokenPipeError)
    with (
        mock.patch.object(streamer.subprocess, 'Popen', return_value=ffmpeg),
        mock.patch.object(streamer.process, 'report_failed_command'),
        mock.patch.object(streamer, 'close_encoder'),
    ):
        assert streamer.run_attempt(
            config, controller, mock.Mock(), mock.Mock(), producer, None, None, None
        ) == (1, False)
    assert controller.state.snapshot()['publish_error'] == 'FFmpeg exited with 1'


def test_dead_overlay_worker_fails_attempt_without_waiting_for_ffmpeg(
    tmp_path: Path,
) -> None:
    config = _config().model_copy(update={'live_overlays': True})
    controller = ControlController(RuntimeState())
    producer = streamer.LiveOverlays(config, set())
    with (tmp_path / 'audio.pipe').open('wb') as audio_pipe:
        ffmpeg = mock.Mock(stdin=audio_pipe, stderr=None)
        ffmpeg.poll.return_value = None
        dead_thread = mock.Mock()
        dead_thread.is_alive.return_value = False
        with (
            mock.patch.object(streamer.subprocess, 'Popen', return_value=ffmpeg),
            mock.patch.object(streamer.threading, 'Thread', return_value=dead_thread),
            mock.patch.object(streamer, 'close_encoder'),
            pytest.raises(OverlayWorkerError, match='Overlay worker stopped'),
        ):
            streamer.run_attempt(
                config,
                controller,
                mock.Mock(),
                mock.Mock(),
                producer,
                None,
                None,
                None,
            )


@pytest.mark.parametrize('progress', [False, True])
def test_connected_twitch_socket_cannot_hide_stuck_encoder(progress: bool) -> None:
    config = _config()
    state = RuntimeState()
    controller = ControlController(state)
    service = providers.adapter_for(config.streaming_service)
    output = ingest_output(config.streaming_service)
    encoder = mock.Mock(stdin=mock.Mock(), stderr=None, pid=123)
    encoder.poll.side_effect = [None, 0]
    with (
        mock.patch.object(streamer.time, 'monotonic', return_value=100) as clock,
        mock.patch.object(streamer.sys, 'platform', 'linux'),
        mock.patch.object(streamer.subprocess, 'Popen', return_value=encoder),
        mock.patch.object(streamer, 'close_encoder'),
        mock.patch.object(streamer, 'TwitchTransport') as transport,
        mock.patch.object(streamer, 'check_internet_connection', return_value='Online'),
    ):
        state.begin_encoder_attempt()
        if progress:
            state.record_output_progress(1000)
        clock.return_value = 130 if progress else 145
        transport.return_value.connected = True
        transport.return_value.failure.return_value = None
        assert streamer.run_attempt(
            config, controller, service, mock.Mock(), None, output, None, None
        ) == (1, False)
    assert 'Encoder output' in str(state.snapshot()['publish_error'])


def test_twitch_transport_failure_supersedes_running_local_preview() -> None:
    config = _config()
    controller = ControlController(RuntimeState())
    service = providers.adapter_for(config.streaming_service)
    output = composition.local_display_output(
        config, ingest_output(config.streaming_service)
    )
    ffmpeg = mock.Mock(stdin=mock.Mock(), stderr=None, pid=123)
    ffmpeg.poll.return_value = None
    audio = mock.Mock(sample_rate=48_000)
    with (
        mock.patch.object(streamer.sys, 'platform', 'linux'),
        mock.patch.object(streamer.subprocess, 'Popen', return_value=ffmpeg),
        mock.patch.object(streamer, 'close_encoder') as close_encoder,
        mock.patch.object(streamer, 'TwitchTransport') as transport,
        mock.patch.object(
            streamer, 'check_internet_connection', return_value='Offline'
        ),
    ):
        transport.return_value.failure.return_value = 'Twitch ingest connection dropped'
        code, stopped = streamer.run_attempt(
            config, controller, service, audio, None, output, None, None
        )
    assert code == 1 and not stopped
    assert (
        controller.state.snapshot()['publish_error']
        == 'Twitch ingest connection dropped. Offline'
    )
    close_encoder.assert_called_once()
    audio.attach_output.assert_called_with(None)


def test_failed_encoder_reports_the_network_cause_in_status() -> None:
    config = _config()
    controller = ControlController(RuntimeState())
    ffmpeg = mock.Mock(
        stdin=mock.Mock(),
        stderr=BytesIO(b'Failed to resolve hostname: private-key\n'),
    )
    ffmpeg.poll.return_value = 1
    ffmpeg.wait.return_value = 1
    with (
        mock.patch.object(streamer.subprocess, 'Popen', return_value=ffmpeg),
        mock.patch.object(streamer, 'close_encoder'),
        mock.patch(
            'streamo.network.socket.create_connection', side_effect=TimeoutError
        ),
    ):
        code, stopped = streamer.run_attempt(
            config,
            controller,
            providers.adapter_for(config.streaming_service),
            mock.Mock(sample_rate=48000),
            None,
            ingest_output(config.streaming_service),
            None,
            None,
        )
    assert code == 1 and not stopped
    message = controller.state.snapshot()['publish_error']
    assert isinstance(message, str)
    assert 'Cannot resolve the Twitch hostname' in message
    assert 'No internet connectivity detected' in message
    assert 'private-key' not in message


def test_overlay_worker_failure_is_reported_in_status() -> None:
    config = _config().model_copy(update={'local_display': False})
    controller = ControlController(RuntimeState())
    service = providers.adapter_for(config.streaming_service)
    with mock.patch.object(
        streamer, 'run_attempt', side_effect=OverlayWorkerError('worker died')
    ):
        result = streamer.stream(config, controller, service, initial_image_paths=set())
    assert result == 1
    assert controller.state.snapshot()['state'] == 'failed'
    assert controller.state.snapshot()['publish_error'] == 'worker died'


def test_non_linux_local_display_limitation_is_reported() -> None:
    config = _config()
    controller = ControlController(RuntimeState())
    service = providers.adapter_for(config.streaming_service)
    with (
        mock.patch.object(streamer.sys, 'platform', 'darwin'),
        mock.patch.object(
            streamer, 'run_attempt', side_effect=OverlayWorkerError('worker died')
        ),
    ):
        streamer.stream(config, controller, service, initial_image_paths=set())
    display = controller.state.snapshot()['local_display']
    assert display == {
        'requested': True,
        'connected': False,
        'playing': False,
        'error': 'Automatic local display requires Linux DRM',
    }


def test_local_ffplay_command_uses_fullscreen_silent_mpegts() -> None:
    command = local_ffplay_command()

    assert '-fs' in command
    assert '-an' in command
    assert command[-3:] == ['-f', 'mpegts', LOCAL_DISPLAY_URL]


@pytest.mark.parametrize(
    ('ingest', 'container'),
    [
        (
            {
                'protocol': 'rtmp',
                'server_url': 'rtmp://ingest.test/app',
                'stream_key': 'private/key value',
            },
            'flv',
        ),
        (
            {
                'protocol': 'rtmps',
                'server_url': 'rtmps://ingest.test/app',
                'stream_key': 'private/key value',
            },
            'flv',
        ),
        (
            {
                'protocol': 'srt',
                'url': 'srt://ingest.test:9000',
                'passphrase': 'private/key value',
            },
            'mpegts',
        ),
        (
            {
                'protocol': 'hls',
                'upload_url': 'https://ingest.test/{stream_key}/live.m3u8',
                'stream_key': 'private/key value',
                'segment_duration': 2,
            },
            'mpegts',
        ),
        (
            {
                'protocol': 'icecast',
                'server_url': 'icecast://ingest.test:8000',
                'mountpoint': '/live',
                'password': 'private/key value',
            },
            'adts',
        ),
    ],
)
def test_failure_logs_hide_ingest_urls_and_secrets(
    ingest: dict[str, object], container: str, caplog: pytest.LogCaptureFixture
) -> None:
    service = provider_config.CustomService.model_validate(
        {
            'service': 'custom',
            'ingest': ingest,
            'encoding': {
                'container': container,
                'audio': {
                    'codec': 'aac',
                    'bitrate': '160k',
                    'sample_rate': 48000,
                    'channels': 2,
                },
            },
        }
    )
    output = composition.local_display_output(_config(), ingest_output(service))
    url = output.destinations[0].url
    secret = 'private/key value'
    variants = [
        url,
        unquote_plus(url),
        providers.tee_escape(url),
        secret,
        quote(secret, safe=''),
        quote_plus(secret),
    ]
    stderr = '\n'.join(variants) + '\nConnection refused; frame=10'
    if ingest['protocol'] == 'hls':
        stderr += '\n' + url.replace('live.m3u8', 'live0001.ts')

    streamer.process.report_failed_command(
        ['ffmpeg', *output.redacted_arguments()],
        None,
        streamer.redacted_ffmpeg_stderr(stderr, output, service),
    )

    assert all(v not in caplog.text for v in variants)
    assert 'Connection refused; frame=10' in caplog.text
    assert '[REDACTED]' in caplog.text
    assert '127.0.0.1' in caplog.text


def test_drm_connected_reads_any_connected_connector(tmp_path: Path) -> None:
    disconnected = tmp_path / 'card0-HDMI-A-1' / 'status'
    connected = tmp_path / 'card0-HDMI-A-2' / 'status'
    disconnected.parent.mkdir()
    connected.parent.mkdir()
    disconnected.write_text('disconnected\n')
    connected.write_text('connected\n')

    assert drm_connected(tmp_path)


def test_local_display_follows_connector_transitions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    status = tmp_path / 'card0-HDMI-A-1' / 'status'
    status.parent.mkdir()
    status.write_text('disconnected\n')
    players: list[FakePlayer] = []
    calls: list[dict[str, object]] = []

    def popen(command: list[str], **kwargs: object) -> FakePlayer:
        calls.append({'command': command, **kwargs})
        player = FakePlayer()
        players.append(player)
        return player

    monkeypatch.setattr(streamer.subprocess, 'Popen', popen)
    state = RuntimeState()
    display = LocalDisplayController(state, tmp_path)

    display.update()
    status.write_text('connected\n')
    display.update()
    display.update()
    status.write_text('disconnected\n')
    display.update()
    status.write_text('connected\n')
    display.update()
    display.close()

    assert len(players) == 2
    assert players[0].terminated
    assert players[1].terminated
    assert calls[0]['command'] == local_ffplay_command()
    assert calls[0]['env'] == {**streamer.os.environ, 'SDL_VIDEODRIVER': 'KMSDRM'}
    assert state.snapshot()['local_display']['playing'] is False


def test_local_display_restarts_after_delay_without_connector_transition(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    status = tmp_path / 'card0-HDMI-A-1' / 'status'
    status.parent.mkdir()
    status.write_text('connected\n')
    players: list[FakePlayer] = []
    now = 100.0
    monkeypatch.setattr(streamer.time, 'monotonic', lambda: now)
    monkeypatch.setattr(
        streamer.subprocess,
        'Popen',
        lambda *args, **kwargs: players.append(FakePlayer()) or players[-1],
    )
    state = RuntimeState()
    display = LocalDisplayController(state, tmp_path)

    display.update()
    players[0].returncode = 1
    display.update()
    assert len(players) == 1
    assert state.snapshot()['local_display']['error'] == 'Local display player exited'
    now = 104.99
    display.update()
    assert len(players) == 1
    now = 105.0
    display.update()

    assert len(players) == 2


def test_local_display_ignores_player_launch_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    status = tmp_path / 'card0-HDMI-A-1' / 'status'
    status.parent.mkdir()
    status.write_text('connected\n')
    launches = 0

    def popen(*args: object, **kwargs: object) -> None:
        nonlocal launches
        launches += 1
        raise OSError('no DRM device')

    monkeypatch.setattr(streamer.subprocess, 'Popen', popen)
    state = RuntimeState()
    display = LocalDisplayController(state, tmp_path)

    display.update()
    assert 'Could not start' in state.snapshot()['local_display']['error']
    status.write_text('disconnected\n')
    display.update()
    status.write_text('connected\n')
    display.update()

    assert launches == 2


def test_disconnect_reaps_slow_player_without_waiting(tmp_path: Path) -> None:
    display = LocalDisplayController(RuntimeState(), tmp_path)
    player = mock.Mock()
    player.poll.return_value = None
    display.player = player
    with mock.patch.object(streamer.time, 'monotonic', return_value=100) as clock:
        display.update()
        player.terminate.assert_called_once()
        player.wait.assert_not_called()
        clock.return_value = 105
        display.update()
        player.kill.assert_called_once()
        player.wait.assert_not_called()


class FakePlayer:
    def __init__(self) -> None:
        self.stderr = None
        self.returncode: int | None = None
        self.terminated = False

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 0

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode or 0
