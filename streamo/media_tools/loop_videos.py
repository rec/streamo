#!/usr/bin/env python3
import sys
from pathlib import Path
from subprocess import CalledProcessError
from typing import Annotated, cast

import tyro
from pydantic import BaseModel
from reccy.runtime.process import run_silent

from .media_output import new_media_output


class LoopVideos(BaseModel, frozen=True):
    """Create forward/backward loops beside each source without replacing files."""

    videos: Annotated[list[Path], tyro.conf.Positional]


def main() -> None:
    options = tyro.cli(LoopVideos, prog='python -m streamo.media_tools.loop_videos')
    for video in options.videos:
        loop_video(video)


def loop_video(video: Path) -> Path:
    if not video.exists():
        sys.exit(f'{video} does not exist')

    frame_count = count_frames(video)
    if frame_count < 3:
        sys.exit(f'{video} has fewer than 3 frames')

    output = looped_path(video)
    with new_media_output(output) as temporary:
        run_silent(ffmpeg_command(video, temporary, frame_count))
    return output


def looped_path(video: Path) -> Path:
    return video.with_name(f'{video.stem}-looped{video.suffix}')


def is_named_loop(video: Path) -> bool:
    return video.stem.lower().endswith('-looped')


def looped_output(video: Path) -> Path:
    return video.parent / 'loops' / looped_path(video).name


def archive_loop(video: Path, preview: Path) -> None:
    """Keep both sources until both destination names are reserved."""
    output = looped_output(video)
    original = video.parent / 'originals' / video.name
    output.parent.mkdir(exist_ok=True)
    original.parent.mkdir(exist_ok=True)
    output.hardlink_to(preview)
    try:
        original.hardlink_to(video)
    except OSError:
        if output.samefile(preview):
            output.unlink()
        raise
    print(f'Moving original to {original}...')
    if video.samefile(original):
        video.unlink()
    preview.unlink()


def count_frames(video: Path) -> int:
    try:
        result = run_silent(
            [
                'ffprobe',
                '-v',
                'error',
                '-select_streams',
                'v:0',
                '-count_frames',
                '-show_entries',
                'stream=nb_read_frames',
                '-of',
                'default=nokey=1:noprint_wrappers=1',
                video.as_posix(),
            ],
            text=True,
        )
        count = int(cast(str, result.stdout).strip())
    except (CalledProcessError, OSError, ValueError):
        sys.exit(f'{video}: could not determine video frame count')
    if count <= 0:
        sys.exit(f'{video}: video frame count must be positive')
    if count >= 300:
        print(
            f'Warning: reversing {video} buffers all {count} decoded frames '
            f'in memory (about {count * 1920 * 1080 * 1.5 / 2**30:.1f} GiB '
            'at 1080p, more for larger frames).',
            file=sys.stderr,
        )
    return count


def ffmpeg_command(video: Path, output: Path, frame_count: int) -> list[str]:
    last_reverse_frame = frame_count - 1
    filters = (
        '[0:v]split=2[fwd][revsrc];'
        '[fwd]setpts=PTS-STARTPTS[fwd];'
        f'[revsrc]reverse,trim=start_frame=1:end_frame={last_reverse_frame},'
        'setpts=PTS-STARTPTS[rev];'
        '[fwd][rev]concat=n=2:v=1:a=0[out]'
    )
    return [
        'ffmpeg',
        '-hide_banner',
        '-n',
        '-i',
        video.as_posix(),
        '-filter_complex',
        filters,
        '-map',
        '[out]',
        '-an',
        '-c:v',
        'libx264',
        '-pix_fmt',
        'yuv420p',
        '-movflags',
        '+faststart',
        output.as_posix(),
    ]


if __name__ == '__main__':
    main()
