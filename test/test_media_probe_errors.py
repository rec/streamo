import subprocess
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

from streamo.media_tools import loop_videos, media_output


@pytest.mark.parametrize(
    ('module', 'probe', 'output'),
    [
        (loop_videos, loop_videos.count_frames, 'N/A'),
        (media_output, media_output.probe_duration, 'nan'),
        (media_output, media_output.probe_duration, '0'),
        (media_output, media_output.probe_duration, 'inf'),
    ],
)
def test_invalid_probe_result_names_the_file(
    module: ModuleType,
    probe: Callable[[Path], float | int],
    output: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        module,
        'run_silent',
        lambda command, text=True: subprocess.CompletedProcess(
            command, 0, stdout=output
        ),
    )
    path = Path('broken.mp4')
    with pytest.raises(SystemExit, match='broken.mp4'):
        probe(path)
