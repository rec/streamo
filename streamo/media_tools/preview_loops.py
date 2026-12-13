#!/usr/bin/env python3
import sys
import tempfile
from pathlib import Path
from typing import Annotated

import tyro
from pydantic import BaseModel
from reccy.runtime.process import run_silent

from . import loop_videos
from .media_output import probe_duration


class PreviewLoops(BaseModel, frozen=True):
    """Preview loop boundaries; accept into loops/ and archive converted sources.

    Files with a -looped suffix move directly to loops/ without a preview.
    """

    videos: Annotated[list[Path], tyro.conf.Positional]


def main() -> None:
    options = tyro.cli(PreviewLoops, prog='python -m streamo.media_tools.preview_loops')
    for video in options.videos:
        preview_loop(video)


def preview_loop(video: Path) -> None:
    if loop_videos.is_named_loop(video):
        print(f'Moving existing loop {video} into {loops_directory(video)}/')
        move_to_loops(video)
        return
    if not video.exists():
        sys.exit(f'{video} does not exist')

    with tempfile.TemporaryDirectory(
        dir=video.parent, prefix='.streamo-loop-test-'
    ) as directory:
        preview = Path(directory) / loop_videos.looped_path(video).name
        playback = Path(directory) / f'{preview.stem}-preview{preview.suffix}'
        print(f'Preparing playback preview for {video}...')
        write_playback_preview(video, playback)
        while True:
            print(f'{video} [r=replay, l=loop, m=mark as looping, return=skip]')
            print(f'Playing preview for {video}...')
            play_preview(playback)
            try:
                answer = input('> ').strip().lower()
            except EOFError:
                print(f'Leaving skipped file in place: {video}')
                return
            except KeyboardInterrupt:
                sys.exit('\nPreview interrupted')
            if answer == 'r':
                continue
            if answer == 'l':
                print(f'Converting {video} into a temporary loop...')
                write_loop(video, preview)
                print(f'Moving accepted loop into {loops_directory(video)}/...')
                loop_videos.archive_loop(video, preview)
                return
            if answer == 'm':
                print(f'Moving looping file into {loops_directory(video)}/...')
                move_to_loops(video)
                return
            if answer == '':
                print(f'Leaving skipped file in place: {video}')
                return
            print('Please enter r, l, m, or return.', file=sys.stderr)


def loops_directory(video: Path) -> Path:
    return video.parent / 'loops'


def move_to_loops(video: Path) -> Path:
    if not video.exists():
        sys.exit(f'{video} does not exist')
    if video.parent.name == 'loops':
        return video
    loops = loops_directory(video)
    loops.mkdir(exist_ok=True)
    target = loops / video.name
    if target.exists():
        sys.exit(f'{target} already exists')
    target.hardlink_to(video)
    video.unlink()
    return target


def write_loop(video: Path, output: Path) -> None:
    frame_count = loop_videos.count_frames(video)
    if frame_count < 3:
        sys.exit(f'{video} has fewer than 3 frames')
    run_silent(loop_videos.ffmpeg_command(video, output, frame_count))


def play_preview(video: Path) -> None:
    run_silent(preview_command(video))


def write_playback_preview(video: Path, output: Path) -> None:
    run_silent(playback_preview_command(video, output, duration=probe_duration(video)))


def playback_preview_command(
    video: Path, output: Path, *, duration: float
) -> list[str]:
    tail_start = max(0.0, duration - 2.0)
    head_end = min(2.0, duration)
    filters = (
        f'[0:v]trim=start={tail_start:.3f}:end={duration:.3f},'
        'setpts=PTS-STARTPTS[tail];'
        f'[0:v]trim=start=0.000:end={head_end:.3f},'
        'setpts=PTS-STARTPTS[head];'
        '[tail][head]concat=n=2:v=1:a=0[out]'
    )
    return [
        'ffmpeg',
        '-hide_banner',
        '-y',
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


def preview_command(video: Path) -> list[str]:
    return [
        'ffplay',
        '-hide_banner',
        '-loglevel',
        'warning',
        '-autoexit',
        video.as_posix(),
    ]


if __name__ == '__main__':
    main()
