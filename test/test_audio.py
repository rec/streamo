import os
import time
import wave
from pathlib import Path
from unittest import mock

import numpy as np

from streamo.audio import AudioCapture
from streamo.runtime import RuntimeState


def test_stalled_output_drops_old_audio_and_recovers(tmp_path: Path) -> None:
    read_fd, write_fd = os.pipe()
    state = RuntimeState()
    with (
        os.fdopen(read_fd, 'rb', buffering=0) as source,
        os.fdopen(write_fd, 'wb', buffering=0) as output,
    ):
        audio = AudioCapture('unused', 2, 48000, output, state)
        audio.capture = mock.Mock(active=True)
        os.set_blocking(read_fd, False)
        while True:
            try:
                os.write(write_fd, b'\0' * 4096)
            except BlockingIOError:
                break
        audio.last_write = time.monotonic() - 2
        block = np.full((1024, 3), -0.5, dtype=np.float32)
        for _ in range(100):
            audio.callback(block, len(block), None, '')
        audio.update()
        assert state.snapshot()['audio_dropped_frames'] > 0
        assert state.snapshot()['audio_error'] is not None
        while source.read(65536):
            pass
        block = np.full((1024, 3), 0.25, dtype=np.float32)
        audio.callback(block, len(block), None, '')
        audio.update()
        assert state.snapshot()['audio_error'] is None
        assert state.snapshot()['audio_last_error'] is not None
        captured = bytearray()
        for _ in range(48):
            audio.callback(block, len(block), None, '')
            audio.update()
            captured.extend(source.read(65536) or b'')
        samples = np.frombuffer(captured, dtype=np.float32).reshape(-1, 2)
        assert len(samples) >= 48000
        assert np.all(samples == 0.25)
        with wave.open(str(tmp_path / 'recovered.wav'), 'wb') as recording:
            recording.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
            recording.writeframes((samples * 32767).astype('<i2').tobytes())


def test_capture_failure_is_reported_and_retried(tmp_path: Path) -> None:
    with (
        (tmp_path / 'output').open('wb') as output,
        mock.patch('streamo.audio.time.monotonic', return_value=100.0) as clock,
    ):
        state = RuntimeState()
        audio = AudioCapture('missing', 1, 48000, output, state)
        first = mock.Mock(active=True)
        second = mock.Mock(active=True)
        with mock.patch(
            'streamo.audio.sounddevice.InputStream',
            side_effect=[OSError, first, OSError, second],
        ) as capture:
            audio.update()
            assert 'unavailable' in str(state.snapshot()['audio_error'])
            clock.return_value = 104.99
            audio.update()
            assert capture.call_count == 1
            clock.return_value = 105.0
            audio.update()
            first.start.assert_called_once()
            first.active = False
            clock.return_value = 105.25
            audio.update()
            first.close.assert_called_once()
            clock.return_value = 106.24
            audio.update()
            assert capture.call_count == 2
            clock.return_value = 106.25
            audio.update()
            assert capture.call_count == 3
            clock.return_value = 111.24
            audio.update()
            assert capture.call_count == 3
            clock.return_value = 111.25
            audio.update()
            second.start.assert_called_once()


def test_capture_drains_multiple_blocks_per_tick(tmp_path: Path) -> None:
    with (tmp_path / 'output').open('w+b', buffering=0) as output:
        state = RuntimeState()
        audio = AudioCapture('unused', 1, 192000, output, state)
        audio.capture = mock.Mock(active=True)
        block = np.full((1024, 2), 0.25, dtype=np.float32)
        for _ in range(96):
            for _ in range(2):
                audio.callback(block, len(block), None, '')
            audio.update()
        assert state.snapshot()['audio_dropped_frames'] == 0
        output.seek(0)
        samples = np.frombuffer(output.read(), dtype=np.float32).reshape(-1, 2)
        assert samples.shape == (192 * 1024, 2)
        assert np.all(samples == 0.25)
        with wave.open(str(tmp_path / 'capture.wav'), 'wb') as recording:
            recording.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
            recording.writeframes((samples[::4] * 32767).astype('<i2').tobytes())


def test_partial_writes_preserve_sample_alignment(tmp_path: Path) -> None:
    with (tmp_path / 'output').open('wb') as output:
        audio = AudioCapture('unused', 1, 48000, output, RuntimeState())
        audio.capture = mock.Mock(active=True)
        audio.pending = b'abcdefgh'
        with mock.patch('streamo.audio.os.write', side_effect=[3, BlockingIOError()]):
            audio.update()
        assert audio.pending == b'defgh'


def test_reconnecting_discards_old_audio_and_starts_on_frame_boundary(
    tmp_path: Path,
) -> None:
    state = RuntimeState()
    audio = AudioCapture('unused', 1, 48000, None, state)
    audio.capture = mock.Mock(active=True)
    audio.pending = b'12345'
    audio.attach_output(None)
    old = np.full((48000, 2), -0.5, dtype=np.float32)
    audio.callback(old, len(old), None, '')
    audio.update()
    with (tmp_path / 'reconnected.pcm').open('w+b') as output:
        audio.attach_output(output)
        new = np.full((48000, 2), 0.25, dtype=np.float32)
        for start in range(0, len(new), 1024):
            block = new[start : start + 1024]
            audio.callback(block, len(block), None, '')
            audio.update()
        output.seek(0)
        samples = np.frombuffer(output.read(), dtype=np.float32).reshape(-1, 2)
    assert len(samples) == 48000
    assert np.all(samples == 0.25)
    assert state.snapshot()['audio_dropped_frames'] == 48001
    with wave.open(str(tmp_path / 'reconnected.wav'), 'wb') as recording:
        recording.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
        recording.writeframes((samples * 32767).astype('<i2').tobytes())
