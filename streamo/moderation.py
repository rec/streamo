import base64
import enum
import hashlib
import io
import threading
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from reccy.runtime.files import atomic_output

from .images import IMAGE_PUBLICATION_LOCK, image_paths, load_image


class ImageDecision(enum.StrEnum):
    approved = enum.auto()
    rejected = enum.auto()


class ImageDecisions(BaseModel, frozen=True):
    decisions: dict[str, ImageDecision] = Field(default_factory=dict)
    revisions: dict[str, str] = Field(default_factory=dict)

    model_config = ConfigDict(extra='forbid')


class ImageReview(BaseModel, frozen=True):
    id: str
    revision: str
    decision: ImageDecision = Field(strict=False)

    model_config = ConfigDict(extra='forbid', strict=True)


class ImageQueue(BaseModel, frozen=True):
    after: str = ''
    limit: int = Field(default=50, ge=1, le=100)

    model_config = ConfigDict(extra='forbid', strict=True)


class ImagePreview(BaseModel, frozen=True):
    id: str

    model_config = ConfigDict(extra='forbid', strict=True)


class ImageApproval:
    def __init__(self, image_dir: Path, required: bool) -> None:
        self.image_dir = image_dir
        self.required = required
        self.path = image_dir / '.streamo-image-approval.json'
        self.lock = threading.Lock()
        self.cache: dict[Path, tuple[tuple[int, ...], str]] = {}
        self.records = (
            ImageDecisions.model_validate_json(self.path.read_bytes())
            if self.path.exists()
            else ImageDecisions()
        )

    def revision(self, path: Path) -> str:
        stat = path.stat()
        identity = (
            stat.st_dev,
            stat.st_ino,
            stat.st_size,
            stat.st_mtime_ns,
            stat.st_ctime_ns,
        )
        cached = self.cache.get(path)
        if cached is None or cached[0] != identity:
            with path.open('rb') as file:
                digest = hashlib.file_digest(file, 'sha256').hexdigest()
            self.cache[path] = (identity, digest)
            return digest
        return cached[1]

    def decision(
        self, path: Path, contents: bytes | None = None
    ) -> ImageDecision | None:
        if path.name not in self.records.decisions:
            return None
        revision = (
            self.revision(path)
            if contents is None
            else hashlib.sha256(contents).hexdigest()
        )
        if self.records.revisions.get(path.name) == revision:
            return self.records.decisions[path.name]
        return None

    def allows(self, path: Path, contents: bytes | None = None) -> bool:
        if path.parent != self.image_dir:
            return True
        with self.lock:
            try:
                decision = self.decision(path, contents)
            except OSError:
                return False
            return decision == ImageDecision.approved or (
                decision is None and not self.required
            )

    def queue(self, request: ImageQueue) -> dict[str, object]:
        after = self.image_name(request.after) if request.after else ''
        paths = [p for p in image_paths(self.image_dir) if p.name > after]
        selected = paths[: request.limit]
        with self.lock:
            return {
                'approval_required': self.required,
                'images': [
                    {
                        'id': f'incoming/{p.name}',
                        'state': self.decision(p)
                        or ('pending' if self.required else 'approved'),
                    }
                    for p in selected
                ],
                'next_after': f'incoming/{selected[-1].name}'
                if len(paths) > len(selected)
                else None,
            }

    def review(self, request: ImageReview) -> dict[str, object]:
        with IMAGE_PUBLICATION_LOCK, self.lock:
            path = self.image_path(request.id)
            with path.open('rb') as file:
                revision = hashlib.file_digest(file, 'sha256').hexdigest()
            if request.revision != revision:
                raise ValueError('Photo changed since preview. Preview it again.')
            records = ImageDecisions(
                decisions={**self.records.decisions, path.name: request.decision},
                revisions={**self.records.revisions, path.name: request.revision},
            )
            with atomic_output(self.path) as temporary:
                temporary.write_text(records.model_dump_json(indent=2))
            self.records = records
        return {'id': request.id, 'state': request.decision.value}

    def preview(self, request: ImagePreview) -> dict[str, object]:
        path = self.image_path(request.id)
        contents = path.read_bytes()
        image = load_image(io.BytesIO(contents), 320, 180)
        output = io.BytesIO()
        image.save(output, format='PNG')
        return {
            'id': request.id,
            'revision': hashlib.sha256(contents).hexdigest(),
            'data_url': 'data:image/png;base64,'
            + base64.b64encode(output.getvalue()).decode(),
        }

    def image_path(self, image_id: str) -> Path:
        path = self.image_dir / self.image_name(image_id)
        if path not in image_paths(self.image_dir):
            raise ValueError('Image ID does not exist in the incoming inbox')
        return path

    @staticmethod
    def image_name(image_id: str) -> str:
        parts = image_id.split('/')
        if len(parts) != 2 or parts[0] != 'incoming' or parts[1] in {'', '.', '..'}:
            raise ValueError('Image ID must identify an incoming image')
        if Path(parts[1]).name != parts[1]:
            raise ValueError('Image ID must contain a filename')
        return parts[1]
