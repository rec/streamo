import io
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import pytest
from PIL import Image
from reccy.protocol import ipc, rpc

import streamo.control
from streamo.config import Streamo
from streamo.control import ControlController, HealthPoller
from streamo.provider_config import (
    AudioEncoding,
    CustomService,
    EncodingProfile,
    RtmpIngest,
)
from streamo.providers import adapter_for
from streamo.runtime import RuntimeState
from streamo.twitch_api import TwitchApiError


def test_status_request_returns_runtime_snapshot() -> None:
    state = RuntimeState()
    state.set_state('streaming')
    state.set_ffmpeg(alive=True)
    controller = ControlController(state=state)

    response = controller.handle_request(rpc.Request(command='status'))

    assert response == {**state.snapshot(), 'overlays': {'enabled': False}}


def test_status_never_waits_for_provider_and_reports_health_failure() -> None:
    state = RuntimeState()
    service = mock.Mock()
    controller = ControlController(state=state, service=service)
    controller.handle_request(rpc.Request(command='status'))
    service.health.assert_not_called()
    service.health.side_effect = OSError('unavailable')
    poller = HealthPoller(service, state)
    poller.poll()
    assert state.snapshot()['remote_health_error'] is not None
    service.health.side_effect = None
    service.health.return_value = None
    poller.poll()
    assert state.snapshot()['remote_health_error'] is None


def test_health_poller_close_bounds_wait_for_inflight_request() -> None:
    entered = threading.Event()
    release = threading.Event()
    service = mock.Mock()

    def health() -> None:
        entered.set()
        assert release.wait(5)

    service.health.side_effect = health
    poller = HealthPoller(service, RuntimeState())
    poller.start()
    assert entered.wait(5)
    closed = threading.Event()
    closer = threading.Thread(target=lambda: (poller.close(), closed.set()))
    closer.start()
    assert not closed.wait(0.05)
    assert closed.wait(3)
    release.set()
    closer.join()
    poller.thread.join(1)


def test_health_failure_explanation_survives_until_a_successful_query(
    caplog: pytest.LogCaptureFixture,
) -> None:
    state = RuntimeState()
    service = mock.Mock()
    message = 'Cannot resolve the Twitch hostname. Internet connectivity is available'
    service.health.side_effect = TwitchApiError(message)
    poller = HealthPoller(service, state)
    with caplog.at_level('INFO', logger='streamo.runtime'):
        poller.poll()
        poller.poll()
        assert state.snapshot()['remote_health_error'] == message
        service.health.side_effect = None
        service.health.return_value = None
        poller.poll()
        poller.poll()
    assert state.snapshot()['remote_health_error'] is None
    assert state.events_since(0)['events'][0]['detail'] == message
    assert caplog.messages.count(f'Provider health query failed: {message}') == 1
    assert caplog.messages.count('Provider health query recovered') == 1
    assert len(caplog.records) == 2
    assert caplog.records[0].levelname == 'WARNING'
    assert caplog.records[1].levelname == 'INFO'


def test_mute_and_unmute_requests_change_runtime_state() -> None:
    state = RuntimeState()
    state.set_state('streaming')
    controller = ControlController(state=state)

    assert controller.handle_request(rpc.Request(command='mute')) == 'ok'
    assert state.snapshot()['muted'] is True
    assert controller.handle_request(rpc.Request(command='unmute')) == 'ok'
    assert state.snapshot()['muted'] is False


def test_stop_request_is_queued() -> None:
    controller = ControlController(state=RuntimeState())

    response = controller.handle_request(rpc.Request(command='stop'))

    assert response == 'ok'
    assert controller.stop_requested.is_set()


def test_unknown_request_returns_rpc_error() -> None:
    controller = ControlController(state=RuntimeState())

    response = controller.handle_request(rpc.Request(command='missing'))

    assert response == ipc.Error(type='error', message='unknown command missing')


def test_service_status_and_unsupported_capability_are_generic() -> None:
    state = RuntimeState()
    service = CustomService(
        service='custom',
        ingest=RtmpIngest(
            protocol='rtmps',
            server_url='rtmps://ingest.example.test/app',
            stream_key='secret',
        ),
        encoding=EncodingProfile(
            container='flv',
            audio=AudioEncoding(
                codec='aac', bitrate='160k', sample_rate=48_000, channels=2
            ),
        ),
    )
    adapter = adapter_for(service)
    state.configure_service(adapter)
    controller = ControlController(state=state, service=adapter)

    status = controller.handle_request(rpc.Request(command='status'))
    response = controller.handle_request(rpc.Request(command='chat'))

    assert isinstance(status, dict)
    assert status['service'] == 'custom'
    assert status['endpoint_host'] == 'ingest.example.test'
    assert status['capabilities'] == []
    assert response == ipc.Error(type='error', message='Custom does not support chat')


def test_image_request_copies_file_url_to_image_dir(tmp_path: Path) -> None:
    image_dir = tmp_path / 'images'
    source = tmp_path / 'source.png'
    Image.new('RGB', (8, 8), 'red').save(source)
    (image_dir / 'source.png').parent.mkdir(parents=True)
    (image_dir / 'source.png').write_bytes(b'existing')
    controller = ControlController(state=RuntimeState(), image_dir=image_dir)

    response = controller.handle_request(
        rpc.Request(command='image', params={'urls': [source.as_uri()]})
    )

    target = image_dir / 'source-2.png'
    assert response == {'images': [target.as_posix()]}
    assert target.read_bytes() == source.read_bytes()
    assert not any(p.suffix == '.part' for p in image_dir.iterdir())


def test_image_request_downloads_http_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    image_dir = tmp_path / 'images'
    controller = ControlController(state=RuntimeState(), image_dir=image_dir)

    def urlopen(url: str, timeout: int) -> io.BytesIO:
        assert url == 'https://example.test/card.png'
        assert timeout == 10
        image = io.BytesIO()
        Image.new('RGB', (8, 8), 'blue').save(image, 'PNG')
        return io.BytesIO(image.getvalue())

    monkeypatch.setattr(streamo.control, 'urlopen', urlopen)

    response = controller.handle_request(
        rpc.Request(
            command='image',
            params={'urls': ['https://example.test/card.png']},
        )
    )

    target = image_dir / 'card.png'
    assert response == {'images': [target.as_posix()]}
    with Image.open(target) as image:
        assert image.size == (8, 8)


def test_image_request_rejects_unsupported_url() -> None:
    controller = ControlController(state=RuntimeState())

    response = controller.handle_request(
        rpc.Request(command='image', params={'urls': ['ftp://example.test/card.png']})
    )

    assert response == ipc.Error(
        type='error', message='unsupported image URL ftp://example.test/card.png'
    )


def test_image_request_rejects_malformed_url() -> None:
    controller = ControlController(state=RuntimeState())
    response = controller.handle_request(
        rpc.Request(command='image', params={'urls': ['http://[broken']})
    )
    assert isinstance(response, ipc.Error)
    assert 'invalid image URL' in response.message


def test_image_batch_failure_publishes_nothing(tmp_path: Path) -> None:
    source = tmp_path / 'good.png'
    Image.new('RGB', (8, 8), 'blue').save(source)
    invalid = tmp_path / 'bad.png'
    invalid.write_bytes(b'not an image')
    directory = tmp_path / 'images'
    controller = ControlController(RuntimeState(), image_dir=directory)
    result = controller.handle_request(
        rpc.Request(
            command='image',
            params={
                'urls': [source.as_uri(), invalid.as_uri()],
            },
        )
    )
    assert isinstance(result, ipc.Error)
    assert list(directory.iterdir()) == []


def test_failed_second_publication_rolls_back_first(tmp_path: Path) -> None:
    source = tmp_path / 'card.png'
    Image.new('RGB', (8, 8), 'blue').save(source)
    directory = tmp_path / 'uploads'
    link = Path.hardlink_to

    def fail_second(target: Path, staged: Path) -> None:
        if target.name == 'card-2.png':
            raise OSError('disk full')
        link(target, staged)

    with (
        mock.patch.object(Path, 'hardlink_to', fail_second),
        pytest.raises(streamo.control.ImageStoreError, match='disk full'),
    ):
        streamo.control.store_images(directory, [source.as_uri()] * 2)
    assert list(directory.iterdir()) == []


def test_concurrent_image_uploads_keep_both_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources = [tmp_path / str(i) / 'card.png' for i in range(2)]
    for color, source in zip(('red', 'blue'), sources, strict=True):
        source.parent.mkdir()
        Image.new('RGB', (8, 8), color).save(source)
    image_dir = tmp_path / 'images'
    controller = ControlController(RuntimeState(), image_dir=image_dir)
    barrier = threading.Barrier(2)
    original = streamo.control.unique_image_path
    calls = 0
    lock = threading.Lock()

    def concurrent_path(directory: Path, name: str) -> Path:
        nonlocal calls
        path = original(directory, name)
        if directory != image_dir:
            return path
        with lock:
            calls += 1
            first_round = calls <= 2
        if first_round:
            try:
                barrier.wait(timeout=0.05)
            except threading.BrokenBarrierError:
                pass
        return path

    monkeypatch.setattr(streamo.control, 'unique_image_path', concurrent_path)
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(
            executor.map(
                lambda source: controller.handle_request(
                    rpc.Request(command='image', params={'urls': [source.as_uri()]})
                ),
                sources,
            )
        )
    paths = [Path(response['images'][0]) for response in responses]
    assert len(set(paths)) == 2
    assert {p.read_bytes() for p in paths} == {p.read_bytes() for p in sources}


def test_image_filesystem_errors_return_rpc_errors(tmp_path: Path) -> None:
    image_dir = tmp_path / 'images'
    image_dir.write_text('not a directory')
    controller = ControlController(RuntimeState(), image_dir=image_dir)
    source = tmp_path / 'source.png'
    Image.new('RGB', (8, 8), 'red').save(source)
    response = controller.handle_request(
        rpc.Request(command='image', params={'urls': [source.as_uri()]})
    )
    assert isinstance(response, ipc.Error)
    with mock.patch('streamo.control.remove_last_image', side_effect=OSError('denied')):
        response = controller.handle_request(rpc.Request(command='remove_last_image'))
    assert isinstance(response, ipc.Error)
    assert 'denied' in response.message


def test_remove_last_image_can_be_repeated_until_directory_is_empty(
    tmp_path: Path,
) -> None:
    image_dir = tmp_path / 'images'
    image_dir.mkdir()
    first = image_dir / 'first.jpg'
    second = image_dir / 'second.jpg'
    first.write_bytes(b'first')
    second.write_bytes(b'second')
    first.touch()
    second.touch()
    controller = ControlController(state=RuntimeState(), image_dir=image_dir)

    first_response = controller.handle_request(rpc.Request(command='remove_last_image'))
    second_response = controller.handle_request(
        rpc.Request(command='remove_last_image')
    )
    empty_response = controller.handle_request(rpc.Request(command='remove_last_image'))

    assert first_response == {'removed': second.as_posix()}
    assert second_response == {'removed': first.as_posix()}
    assert empty_response == {'removed': None}


def test_daemon_uses_standard_reccy_control_path() -> None:
    streamo = Streamo.model_construct(home=Path('/tmp/streamo-home'))

    assert streamo.control_endpoint == Path(
        '/tmp/streamo-home/.local/state/streamo/gui.sock'
    )
