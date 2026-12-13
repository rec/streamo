import sys
from collections.abc import Generator
from contextlib import contextmanager
from math import isfinite
from pathlib import Path
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory
from typing import cast

from reccy.runtime.process import run_silent


def probe_duration(video: Path) -> float:
    try:
        result = run_silent(
            [
                'ffprobe',
                '-v',
                'error',
                '-show_entries',
                'format=duration',
                '-of',
                'default=nokey=1:noprint_wrappers=1',
                video.as_posix(),
            ],
            text=True,
        )
        seconds = float(cast(str, result.stdout).strip())
    except (CalledProcessError, OSError, ValueError):
        sys.exit(f'{video}: could not determine video duration')
    if not isfinite(seconds) or seconds <= 0:
        sys.exit(f'{video}: video duration must be finite and positive')
    return seconds


@contextmanager
def new_media_output(output: Path) -> Generator[Path]:
    """Publish a completed render without ever replacing an existing file."""
    if output.exists():
        raise FileExistsError(f'{output} already exists')
    with TemporaryDirectory(dir=output.parent, prefix='.streamo-render-') as directory:
        temporary = Path(directory) / output.name
        yield temporary
        output.hardlink_to(temporary)
