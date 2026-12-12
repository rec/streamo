import random
import threading
from io import BytesIO
from math import cos, sin
from pathlib import Path
from typing import TYPE_CHECKING

from PIL import Image, UnidentifiedImageError
from reccy.runtime.logging import get_logger

from .image_transform import (
    DEFAULT_PHOTO_PAN_FRACTION,
    DEFAULT_PHOTO_ZOOM_DELTA,
    ImageTransform,
)

LOGGER = get_logger(__name__)
IMAGE_PUBLICATION_LOCK = threading.RLock()

if TYPE_CHECKING:
    from .moderation import ImageApproval


class ImageScheduler:
    def __init__(
        self,
        image_dirs: list[Path] | Path,
        randomizer: random.Random | None = None,
        *,
        initial_paths: set[Path] | None = None,
        session_weight: int = 3,
        approval: 'ImageApproval | None' = None,
        directory_weights: list[int] | None = None,
    ) -> None:
        self.image_dirs = [image_dirs] if isinstance(image_dirs, Path) else image_dirs
        self.approval = approval
        self.trusted_dirs = [
            d for d in self.image_dirs if approval is None or d != approval.image_dir
        ]
        self.randomizer = randomizer or random.Random()
        self.known = (
            {p for d in self.image_dirs for p in image_paths(d)}
            if initial_paths is None
            else set(initial_paths)
        )
        self.session_paths: set[Path] = set()
        self.unseen_session: dict[Path, list[Path]] = {}
        self.session_pending: dict[Path, list[Path]] = {}
        self.archive_pending: dict[Path, list[Path]] = {}
        self.session_weight = session_weight
        self.session_remaining = session_weight
        self.directory_weights = (
            directory_weights
            if directory_weights is not None
            else list(range(len(self.image_dirs), 0, -1))
        )

    def next_image(self) -> Path | None:
        current = {p for d in self.image_dirs for p in image_paths(d)}
        if self.approval is not None:
            current = {p for p in current if self.approval.allows(p)}
        new_session = sorted(current - self.known)
        self.known = current
        self.session_paths.intersection_update(current)
        self.unseen_session = self.pending_paths(self.unseen_session, current)
        self.session_pending = self.pending_paths(self.session_pending, current)
        self.archive_pending = self.pending_paths(self.archive_pending, current)
        if new_session:
            self.randomizer.shuffle(new_session)
            self.session_paths.update(new_session)
            arrivals: dict[Path, list[Path]] = {}
            for path in new_session:
                arrivals.setdefault(path.parent, []).append(path)
            for directory, paths in arrivals.items():
                self.unseen_session.setdefault(directory, [])[:0] = reversed(paths)
        return self.choose_image(current)

    def choose_image(self, current: set[Path]) -> Path | None:
        if unseen := {
            p for paths in self.unseen_session.values() for p in paths if p in current
        }:
            return self.next_from(unseen, self.unseen_session)
        if not current:
            return None
        session = self.session_paths & current
        archive = current - session
        if session and (not archive or self.session_remaining > 0):
            self.session_remaining = max(0, self.session_remaining - 1)
            return self.next_from(session, self.session_pending)
        self.session_remaining = self.session_weight
        return self.next_from(archive, self.archive_pending)

    def id_for(self, path: Path) -> str:
        if self.approval is not None and path.parent == self.approval.image_dir:
            return f'incoming/{path.name}'
        return f'trusted/{self.trusted_dirs.index(path.parent) + 1}/{path.name}'

    def path_for_id(self, image_id: str) -> Path:
        parts = image_id.split('/')
        if len(parts) == 2 and parts[0] == 'incoming' and self.approval is not None:
            directory = self.approval.image_dir
            name = parts[1]
        elif len(parts) == 3 and parts[0] == 'trusted' and parts[1].isdigit():
            index = int(parts[1]) - 1
            if index < 0 or index >= len(self.trusted_dirs):
                raise ValueError('Unknown image directory in ID')
            directory = self.trusted_dirs[index]
            name = parts[2]
        else:
            raise ValueError('Image ID must identify a trusted or incoming image')
        if name in {'', '.', '..'} or Path(name).name != name:
            raise ValueError('Image ID must contain a filename')
        return directory / name

    def next_from(self, paths: set[Path], pending: dict[Path, list[Path]]) -> Path:
        grouped: dict[Path, set[Path]] = {}
        for path in paths:
            grouped.setdefault(path.parent, set()).add(path)
        directories = [d for d in self.image_dirs if d in grouped]
        weights = [
            w
            for d, w in zip(self.image_dirs, self.directory_weights, strict=True)
            if d in grouped
        ]
        directory = self.choose_directory(directories, weights)
        directory_paths = grouped[directory]
        directory_pending = pending.setdefault(directory, [])
        while directory_pending and directory_pending[-1] not in directory_paths:
            directory_pending.pop()
        if not directory_pending:
            directory_pending.extend(sorted(directory_paths))
            self.randomizer.shuffle(directory_pending)
            directory_pending.reverse()
        return directory_pending.pop()

    def choose_directory(self, directories: list[Path], weights: list[int]) -> Path:
        selection = self.randomizer.randrange(sum(weights))
        for directory, weight in zip(directories, weights, strict=True):
            if selection < weight:
                return directory
            selection -= weight
        raise AssertionError('directory selection exceeded configured weights')

    @staticmethod
    def pending_paths(
        pending: dict[Path, list[Path]], current: set[Path]
    ) -> dict[Path, list[Path]]:
        return {
            directory: [p for p in paths if p in current]
            for directory, paths in pending.items()
        }


class ImageFrameProducer:
    def __init__(
        self,
        scheduler: ImageScheduler,
        *,
        width: int,
        height: int,
        frame_rate: int,
        interval: float,
        duration: float,
        fade_in: float,
        fade_out: float,
        transforms: list[ImageTransform] | None = None,
        default_opacity: float = 0.6,
        fit_scale: float = 1.0,
    ) -> None:
        self.scheduler = scheduler
        self.width = width
        self.height = height
        self.frame_rate = frame_rate
        # Configured transforms arrive with their optional values resolved.
        self.transforms = transforms or default_photo_transforms(
            width, height, duration, fade_in, fade_out, default_opacity
        )
        self.fit_scale = fit_scale
        self.interval_frames = max(1, round(interval * frame_rate))
        self.current_path: Path | None = None
        self.current_image: Image.Image | None = None
        self.next_path: Path | None = None
        self.paused = False
        self.frame_index = -1
        self.visible_id: str | None = None

    def frame(self) -> Image.Image | None:
        if not self.paused:
            self.frame_index = (self.frame_index + 1) % self.interval_frames
            if self.frame_index == 0:
                self.current_image = self.next_frame_image()
                self.next_path = self.scheduler.next_image()
        if self.current_image is None or not self.eligible(self.current_path):
            self.visible_id = None
            return None
        elapsed = self.frame_index / self.frame_rate
        previous = self.transforms[0]
        for transform in self.transforms:
            if elapsed < transform.duration:
                fraction = elapsed / transform.duration
                break
            elapsed -= transform.duration
            previous = transform
        else:
            self.visible_id = None
            return None

        start_opacity = previous.opacity
        end_opacity = transform.opacity
        assert start_opacity is not None and end_opacity is not None
        opacity = start_opacity + (end_opacity - start_opacity) * fraction
        if opacity <= 0:
            self.visible_id = None
            return None
        start_offset = previous.offset or (0, 0)
        end_offset = transform.offset or (0, 0)
        offset = tuple(
            a + (b - a) * fraction
            for a, b in zip(start_offset, end_offset, strict=True)
        )
        start_zoom = previous.zoom if previous.zoom is not None else 1
        end_zoom = transform.zoom if transform.zoom is not None else 1
        zoom = start_zoom + (end_zoom - start_zoom) * fraction
        start_rotation = previous.rotation if previous.rotation is not None else 0
        end_rotation = transform.rotation if transform.rotation is not None else 0
        rotation = start_rotation + (end_rotation - start_rotation) * fraction
        scale = (
            min(
                self.width / self.current_image.width,
                self.height / self.current_image.height,
            )
            * self.fit_scale
            * zoom
        )
        center_x = self.width / 2 + offset[0]
        center_y = self.height / 2 + offset[1]
        a, b = cos(rotation) / scale, sin(rotation) / scale
        image = self.current_image.transform(
            (self.width, self.height),
            Image.Transform.AFFINE,
            (
                a,
                b,
                self.current_image.width / 2 - a * center_x - b * center_y,
                -b,
                a,
                self.current_image.height / 2 + b * center_x - a * center_y,
            ),
            resample=Image.Resampling.BICUBIC,
        )
        assert self.current_path is not None
        self.visible_id = self.scheduler.id_for(self.current_path)
        if opacity < 1:
            alpha = round(opacity * 255)
            image.putalpha(
                image.getchannel('A').point([i * alpha // 255 for i in range(256)])
            )
        return image

    def skip(self) -> None:
        self.current_image = None
        self.current_path = None
        self.visible_id = None

    def select_next(self, path: Path) -> None:
        if not self.eligible(path):
            raise ValueError('Next image must exist and be approved')
        # Decode before replacing a pending choice; invalid files preserve it.
        load_image(path, self.width, self.height, upscale=True)
        self.next_path = path

    def snapshot(self) -> dict[str, object]:
        return {
            'paused': self.paused,
            'next_id': self.scheduler.id_for(self.next_path)
            if self.eligible(self.next_path) and self.next_path
            else None,
        }

    def eligible(self, path: Path | None) -> bool:
        return (
            path is not None
            and path.is_file()
            and (
                self.scheduler.approval is None or self.scheduler.approval.allows(path)
            )
        )

    def next_frame_image(self) -> Image.Image | None:
        self.current_path = None
        path = (
            self.next_path
            if self.eligible(self.next_path)
            else self.scheduler.next_image()
        )
        self.next_path = None
        candidates = self.scheduler.known.copy()
        while path is not None:
            candidates.discard(path)
            try:
                approval = self.scheduler.approval
                source_path: Path | BytesIO = path
                if approval is not None and path.parent == approval.image_dir:
                    with IMAGE_PUBLICATION_LOCK:
                        contents = path.read_bytes()
                    if not approval.allows(path, contents):
                        path = self.scheduler.choose_image(candidates)
                        continue
                    source_path = BytesIO(contents)
                with Image.open(source_path) as source:
                    image = source.convert('RGBA')
                self.current_path = path
                return image
            except (
                OSError,
                UnidentifiedImageError,
                Image.DecompressionBombError,
            ) as error:
                LOGGER.error('Could not load image %s: %s', path, error)
            path = self.scheduler.choose_image(candidates)
        return None


def image_paths(image_dir: Path) -> list[Path]:
    if not image_dir.exists():
        return []
    with IMAGE_PUBLICATION_LOCK:
        return sorted(
            p
            for p in image_dir.iterdir()
            if not p.name.startswith('.')
            and p.is_file()
            and p.suffix.lower() in IMAGE_SUFFIXES
        )


def default_photo_transforms(
    width: int,
    height: int,
    duration: float,
    fade_in: float,
    fade_out: float,
    opacity: float,
) -> list[ImageTransform]:
    transforms = []
    for interval, elapsed, alpha in (
        (0, 0, 0),
        (fade_in, fade_in, opacity),
        (duration - fade_in - fade_out, duration - fade_out, opacity),
        (fade_out, duration, 0),
    ):
        progress = elapsed / duration if duration else 0
        pan = -DEFAULT_PHOTO_PAN_FRACTION * progress
        transforms.append(
            ImageTransform(
                duration=interval,
                zoom=1 + DEFAULT_PHOTO_ZOOM_DELTA * progress,
                offset=(round(width * pan), round(height * pan)),
                opacity=alpha,
            )
        )
    return transforms


def load_image(
    path: Path | BytesIO, width: int, height: int, *, upscale: bool = False
) -> Image.Image:
    with Image.open(path) as source:
        image = source.convert('RGBA')
    if upscale:
        scale = min(width / image.width, height / image.height)
        image = image.resize(
            (max(1, round(image.width * scale)), max(1, round(image.height * scale))),
            Image.Resampling.LANCZOS,
        )
    else:
        image.thumbnail((width, height), Image.Resampling.LANCZOS)
    canvas = Image.new('RGBA', (width, height))
    position = ((width - image.width) // 2, (height - image.height) // 2)
    canvas.alpha_composite(image, position)
    return canvas


IMAGE_SUFFIXES = {'.gif', '.jpeg', '.jpg', '.png', '.webp'}
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_SIDE = 2048
