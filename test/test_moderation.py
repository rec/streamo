import base64
import io
from pathlib import Path
from unittest import mock

import pytest
from PIL import Image
from pydantic import ValidationError
from pytest_regressions.data_regression import DataRegressionFixture
from reccy.protocol import ipc, rpc
from test_config import _service

from streamo.config import Streamo
from streamo.control import ControlController
from streamo.images import ImageScheduler
from streamo.moderation import ImageApproval, ImagePreview, ImageQueue, ImageReview
from streamo.overlays import LiveOverlays
from streamo.runtime import RuntimeState


@pytest.fixture
def controller(tmp_path: Path) -> ControlController:
    config = Streamo(
        device_name='unused',
        channel=1,
        video=tmp_path / 'bed.mp4',
        streaming_service=_service(),
        image_dir=[tmp_path],
        image_approval_required=True,
        image_interval=20,
        image_duration=10,
        image_fade=0,
    )
    config.incoming_image_dir.mkdir()
    return ControlController(
        RuntimeState(),
        image_dir=config.incoming_image_dir,
        overlays=LiveOverlays(config, set()),
    )


def test_unreviewed_images_wait_and_rejection_hides_cached_photo(
    controller: ControlController,
) -> None:
    overlays = controller.overlays
    assert overlays is not None
    path = controller.image_dir / 'photo.png'
    Image.new('RGBA', (640, 360), 'red').save(path)
    frame, _ = overlays.frame()
    assert not any(frame)
    reply = controller.handle_request(
        rpc.Request(
            command='image_review',
            params={
                'id': f'incoming/{path.name}',
                'revision': overlays.approval.revision(path),
                'decision': 'approved',
            },
        )
    )
    assert not isinstance(reply, ipc.Error)
    # Finish the empty interval and start the approved image.
    for _ in range(200):
        frame, _ = overlays.frame()
    assert Image.frombytes('RGBA', overlays.size, frame).getpixel((320, 180)) == (
        255,
        0,
        0,
        153,
    )
    reply = controller.handle_request(
        rpc.Request(
            command='image_review',
            params={
                'id': f'incoming/{path.name}',
                'revision': overlays.approval.revision(path),
                'decision': 'rejected',
            },
        )
    )
    assert not isinstance(reply, ipc.Error)
    frame, _ = overlays.frame()
    assert not any(frame)
    assert path.exists()
    assert not ImageApproval(controller.image_dir, required=True).allows(path)


def test_existing_and_new_images_require_approval_and_decisions_survive_restart(
    tmp_path: Path,
) -> None:
    old = tmp_path / 'old.png'
    old.touch()
    approval = ImageApproval(tmp_path, required=True)
    scheduler = ImageScheduler(tmp_path, approval=approval)
    new = tmp_path / 'new.png'
    new.touch()
    assert scheduler.next_image() is None
    approval.review(
        ImageReview(
            id=f'incoming/{old.name}',
            revision=approval.revision(old),
            decision='approved',
        )
    )
    approval.review(
        ImageReview(
            id=f'incoming/{new.name}',
            revision=approval.revision(new),
            decision='rejected',
        )
    )
    assert scheduler.next_image() == old
    restored = ImageApproval(tmp_path, required=True)
    assert restored.allows(old)
    assert not restored.allows(new)
    trusted = ImageApproval(tmp_path, required=False)
    other = tmp_path / 'other.png'
    other.touch()
    assert trusted.allows(other)
    assert not trusted.allows(new)


def test_trusted_directories_ignore_incoming_decisions_for_duplicate_names(
    tmp_path: Path,
) -> None:
    trusted_dirs = [tmp_path / 'one', tmp_path / 'two']
    inbox = trusted_dirs[0] / 'incoming'
    for directory in [*trusted_dirs, inbox]:
        directory.mkdir(parents=True)
        (directory / 'photo.png').touch()
    approval = ImageApproval(inbox, required=True)
    scheduler = ImageScheduler([*trusted_dirs, inbox], approval=approval)
    trusted = [d / 'photo.png' for d in trusted_dirs]
    incoming = inbox / 'photo.png'

    assert approval.queue(ImageQueue())['images'] == [
        {'id': 'incoming/photo.png', 'state': 'pending'}
    ]
    assert all(approval.allows(p) for p in trusted)
    assert not approval.allows(incoming)
    assert [scheduler.id_for(p) for p in trusted] == [
        'trusted/1/photo.png',
        'trusted/2/photo.png',
    ]
    assert scheduler.path_for_id('trusted/2/photo.png') == trusted[1]
    assert scheduler.next_image() in trusted

    approval.review(
        ImageReview(
            id='incoming/photo.png',
            revision=approval.revision(incoming),
            decision='approved',
        )
    )
    assert scheduler.next_image() == incoming
    approval.review(
        ImageReview(
            id='incoming/photo.png',
            revision=approval.revision(incoming),
            decision='rejected',
        )
    )
    assert all(approval.allows(p) for p in trusted)
    assert not approval.allows(incoming)


def test_trusted_photo_displays_while_same_named_incoming_photo_waits(
    controller: ControlController,
) -> None:
    overlays = controller.overlays
    assert overlays is not None
    trusted = controller.image_dir.parent / 'photo.png'
    incoming = controller.image_dir / 'photo.png'
    Image.new('RGBA', (640, 360), 'blue').save(trusted)
    Image.new('RGBA', (640, 360), 'red').save(incoming)

    frame, visual = overlays.frame()
    assert Image.frombytes('RGBA', overlays.size, frame).getpixel((320, 180)) == (
        0,
        0,
        255,
        153,
    )
    assert visual['image_id'] == 'trusted/1/photo.png'
    assert overlays.approval.queue(ImageQueue())['images'] == [
        {'id': 'incoming/photo.png', 'state': 'pending'}
    ]


def test_queue_paginates_and_preview_is_bounded(
    controller: ControlController, data_regression: DataRegressionFixture
) -> None:
    for name in ('a.png', 'b.png', 'c.png'):
        Image.new('RGB', (800, 600), 'blue').save(controller.image_dir / name)
    first = controller.handle_request(
        rpc.Request(command='image_queue', params={'limit': 2})
    )
    second = controller.handle_request(
        rpc.Request(
            command='image_queue', params={'after': 'incoming/b.png', 'limit': 2}
        )
    )
    data_regression.check({'first': first, 'second': second})
    preview = controller.handle_request(
        rpc.Request(command='image_preview', params={'id': 'incoming/a.png'})
    )
    assert isinstance(preview, dict)
    data_url = preview['data_url']
    assert isinstance(data_url, str)
    with Image.open(io.BytesIO(base64.b64decode(data_url.split(',')[1]))) as image:
        assert image.size == (320, 180)
        assert image.getpixel((160, 90)) == (0, 0, 255, 255)


def test_failed_persistence_does_not_approve_an_image(tmp_path: Path) -> None:
    path = tmp_path / 'photo.png'
    path.touch()
    approval = ImageApproval(tmp_path, required=True)
    with mock.patch(
        'streamo.moderation.atomic_output', side_effect=OSError('disk full')
    ):
        with pytest.raises(OSError, match='disk full'):
            approval.review(
                ImageReview(
                    id=f'incoming/{path.name}',
                    revision=approval.revision(path),
                    decision='approved',
                )
            )
    assert not approval.allows(path)
    assert not ImageApproval(tmp_path, required=True).allows(path)


def test_invalid_saved_decisions_fail_instead_of_accepting_images(
    tmp_path: Path,
) -> None:
    (tmp_path / '.streamo-image-approval.json').write_text('broken')
    with pytest.raises(ValidationError):
        ImageApproval(tmp_path, required=False)


@pytest.mark.parametrize(
    'command,params',
    [
        ('image_review', {'id': '../outside.png', 'decision': 'approved'}),
        ('image_review', {'id': 'missing.png', 'decision': 'approved'}),
        ('image_review', {'id': 'incoming/photo.png', 'decision': 'unknown'}),
        ('image_preview', {'id': '../outside.png'}),
        ('image_queue', {'limit': 0}),
        ('image_queue', {'limit': 101}),
    ],
)
def test_review_commands_reject_invalid_requests(
    controller: ControlController, command: str, params: dict[str, object]
) -> None:
    response = controller.handle_request(rpc.Request(command=command, params=params))
    assert isinstance(response, ipc.Error)


@pytest.mark.parametrize('decision', ['approved', 'rejected'])
def test_replacement_does_not_inherit_review(
    controller: ControlController, decision: str
) -> None:
    assert controller.overlays is not None
    approval = controller.overlays.approval
    path = controller.image_dir / 'photo.png'
    Image.new('RGB', (8, 8), 'red').save(path)
    preview = approval.preview(ImagePreview(id='incoming/photo.png'))
    review = ImageReview.model_validate(
        {'id': preview['id'], 'revision': preview['revision'], 'decision': decision}
    )
    approval.review(review)
    controller.handle_request(rpc.Request(command='remove_last_image'))
    Image.new('RGB', (8, 8), 'blue').save(path)
    with pytest.raises(ValueError, match='changed'):
        approval.review(review)
    assert not approval.allows(path)
    assert ImageApproval(controller.image_dir, True).queue(ImageQueue())['images'] == [
        {'id': 'incoming/photo.png', 'state': 'pending'}
    ]


def test_automatic_acceptance_is_default(tmp_path: Path) -> None:
    path = tmp_path / 'photo.png'
    path.touch()
    approval = ImageApproval(tmp_path, required=False)
    assert ImageScheduler(tmp_path, approval=approval).next_image() == path
    assert not approval.path.exists()
    assert approval.queue(ImageQueue())['approval_required'] is False
