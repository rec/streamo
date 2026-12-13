import random
import subprocess as sp
import tomllib
from pathlib import Path

import numpy as np
import pytest
import tyro
from PIL import Image, ImageFont

from streamo.media_tools import render
from streamo.media_tools.render import (
    ffmpeg_command,
    filter_graph,
    format_time,
    plan_toml,
    print_render_schedule,
    scene_start_times,
)
from streamo.media_tools.render_plan import (
    BLACK,
    MAX_XFADE_DURATION,
    Media,
    Render,
    RenderPlan,
    Scene,
    TitleEvent,
    Transition,
    build_plan,
    fade_duration,
    stretch_scenes_for_transitions,
    timeline_duration,
    title_schedule,
)
from streamo.media_tools.title_card import render_markdown_title_card
from streamo.provider_config import VideoEncoding
from streamo.video_probe import VideoProbe, validate_cadence


@pytest.mark.parametrize('duration', [0, -1, float('nan'), float('inf')])
def test_render_rejects_invalid_durations(duration: float) -> None:
    with pytest.raises(ValueError):
        Render(inputs=[Path('clip.mp4')], start_black_duration=duration)
    with pytest.raises(ValueError):
        Media(path=Path('clip.mp4'), duration=duration)


def test_render_cli_and_saved_plan_accept_units() -> None:
    config = tyro.cli(
        Render,
        args=[
            '--inputs',
            'clip.mp4',
            '--duration',
            '1min',
            '--fps',
            '30fps',
            '--width',
            '1.28kpx',
        ],
    )
    assert (config.duration, config.fps, config.width) == (60, 30, 1280)

    plan = RenderPlan.model_validate(
        {
            'render': config.model_dump(),
            'scenes': [
                {
                    'duration': '1min',
                    'media': {'path': 'clip.mp4', 'duration': '60s'},
                }
            ],
        }
    )
    saved = plan_toml(plan)
    assert RenderPlan.model_validate(tomllib.loads(saved)).scenes[0].duration == 60


def test_saved_plan_rejects_missing_transitions_and_excessive_overlap() -> None:
    scene = Scene(media=Media(path=Path('clip.mp4'), duration=2), duration=2)
    with pytest.raises(ValueError, match='one transition'):
        RenderPlan(scenes=[scene, scene])
    with pytest.raises(ValueError, match='overlaps exceed'):
        RenderPlan(scenes=[scene, scene], transitions=[Transition(duration=3)])
    with pytest.raises(ValueError, match='needs scenes'):
        RenderPlan(scenes=[])


def test_saved_plan_rejects_short_timeline_and_out_of_bounds_title() -> None:
    config = Render(
        inputs=[Path('clip.mp4')], duration=10, title_card=Path('title.png')
    )
    scene = Scene(media=Media(path=Path('clip.mp4'), duration=10), duration=10)
    with pytest.raises(ValueError, match='shorter'):
        RenderPlan(render=config.model_copy(update={'duration': 11}), scenes=[scene])
    with pytest.raises(ValueError, match='outside'):
        RenderPlan(
            render=config,
            scenes=[scene],
            title_events=[TitleEvent(start=9, duration=2)],
        )


def test_render_passes_large_filter_graph_through_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = Render(
        inputs=[Path('a.mp4'), Path('b.mp4')],
        output=tmp_path / 'out.mp4',
        duration=3600,
        seed=1,
    )
    plan = build_plan(config, [Media(path=p, duration=10) for p in config.inputs])
    monkeypatch.setattr(render, 'MAX_RENDER_INPUTS', 1000)

    def run_silent(command: list[str]) -> None:
        graph_path = Path(command[command.index('-filter_complex_script') + 1])
        assert graph_path.read_text() == filter_graph(config, plan)[0]
        assert max(map(len, command)) < 1024
        Path(command[-1]).write_bytes(b'completed render')

    monkeypatch.setattr(render, 'run_silent', run_silent)
    render.execute_prepared_plan(config, plan)
    assert config.output is not None
    assert config.output.read_bytes() == b'completed render'


def test_long_render_bounds_ffmpeg_inputs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = Render(
        inputs=[Path('a.mp4')],
        output=tmp_path / 'out.mp4',
        duration=3600,
        seed=1,
    )
    plan = build_plan(config, [Media(path=config.inputs[0], duration=10)])
    input_counts: list[int] = []

    def run_silent(command: list[str]) -> None:
        if '-filter_complex_script' in command:
            input_counts.append(command.count('-i'))
        Path(command[-1]).write_bytes(b'completed render')

    monkeypatch.setattr(render, 'run_silent', run_silent)
    render.execute_prepared_plan(config, plan)
    assert len(input_counts) > 1
    assert max(input_counts) <= render.MAX_RENDER_INPUTS
    assert config.output is not None
    assert config.output.read_bytes() == b'completed render'


@pytest.mark.parametrize('role', ['photo', 'opening title', 'recurring title'])
def test_render_moves_photos_and_keeps_title_cards_fixed(
    tmp_path: Path, role: str
) -> None:
    still = tmp_path / 'still.png'
    image = Image.new('RGB', (160, 90), 'black')
    image.paste('white', (50, 28, 110, 62))
    image.save(still)
    output = tmp_path / 'motion.mp4'
    config = Render(
        inputs=[still],
        output=output,
        duration=2,
        width=160,
        height=90,
        fps=30,
        title_card=None if role == 'photo' else still,
        title_fade=0.1,
    )
    recurring = role == 'recurring title'
    source = Media(path=BLACK if recurring else still, duration=2, is_still=True)
    plan = RenderPlan(
        render=config,
        scenes=[Scene(media=source, duration=2)],
        title_events=[TitleEvent(start=0, duration=2)] if recurring else [],
    )

    render.execute_prepared_plan(config, plan)

    frames = decode_video_frames(output, width=160, height=90)
    assert len(frames) == 60
    first_y, first_x = np.nonzero(frames[4, :, :, 0] > 180)
    last_y, last_x = np.nonzero(frames[-5, :, :, 0] > 180)
    if role == 'photo':
        assert np.ptp(last_x) > np.ptp(first_x)
        assert np.ptp(last_y) > np.ptp(first_y)
        assert last_x.mean() < first_x.mean() - 1
        assert last_y.mean() < first_y.mean() - 1
    else:
        assert (last_x.min(), last_x.max(), last_y.min(), last_y.max()) == (
            first_x.min(),
            first_x.max(),
            first_y.min(),
            first_y.max(),
        )


@pytest.mark.parametrize('title_fade', [0.5, 10.0])
def test_segmented_render_preserves_scene_timing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, title_fade: float
) -> None:
    fixtures = Path(__file__).parent / 'fixtures' / 'render'
    inputs = [fixtures / 'blue-circle.mp4', fixtures / 'red-diamond.mp4']
    config = Render(
        inputs=inputs,
        output=tmp_path / 'single.mp4',
        duration=6,
        seed=1,
        width=160,
        height=90,
        fps=6,
        work_scale=1,
        work_fps=6,
        start_black_duration=1,
        title_fade=title_fade,
    )
    plan = build_plan(config, [Media(path=p, duration=1.5) for p in inputs])
    monkeypatch.setattr(render, 'MAX_RENDER_INPUTS', 1000)
    render.execute_prepared_plan(config, plan)
    segmented = config.model_copy(update={'output': tmp_path / 'segmented.mp4'})
    monkeypatch.setattr(render, 'MAX_RENDER_INPUTS', 4)
    render.execute_prepared_plan(segmented, plan)

    assert config.output is not None and segmented.output is not None
    expected = decode_video_frames(config.output, width=160, height=90)
    actual = decode_video_frames(segmented.output, width=160, height=90)
    assert actual.shape == expected.shape
    assert actual.shape[0] == 36
    assert actual[-1].max() <= 2
    assert expected[-1].max() <= 2
    assert actual[-2].mean() > actual[-1].mean()
    assert np.abs(actual.astype(int) - expected.astype(int)).mean() < 5


def test_segmented_render_meets_strict_movie_cadence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    inputs = [tmp_path / 'red.png', tmp_path / 'blue.png']
    for path in inputs:
        Image.new('RGB', (160, 90), path.stem).save(path)
    output = tmp_path / 'segmented.mp4'
    config = Render(
        inputs=inputs,
        output=output,
        duration=6,
        seed=1,
        width=160,
        height=90,
        fps=30,
        work_scale=1,
        work_fps=30,
        start_black_duration=1.1,
        still_duration=1.37,
        title_fade=0,
        progress=True,
    )
    monkeypatch.setattr(render, 'MAX_RENDER_INPUTS', 4)
    render.render(config)
    times = [
        float(line.removeprefix('rendered_seconds='))
        for line in capsys.readouterr().out.splitlines()
        if line.startswith('rendered_seconds=')
    ]
    assert len(set(times)) > 1
    assert times == sorted(times)
    assert times[-1] == config.duration
    expected = VideoEncoding(resolution='160x90', frame_rate=30)
    video = VideoProbe.read(output).video()
    video.validate_format(output, expected)
    validate_cadence(output, video, expected)


def test_many_render_segments_keep_exact_frame_cadence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunk = tmp_path / 'source.mp4'
    sp.run(
        [
            'ffmpeg',
            '-v',
            'error',
            '-f',
            'lavfi',
            '-i',
            'color=s=64x48:r=30',
            '-frames:v',
            '31',
            '-c:v',
            'libx264',
            str(chunk),
        ],
        check=True,
    )
    output = tmp_path / 'joined.mp4'
    config = Render(
        inputs=[chunk], output=output, duration=310, width=64, height=48, fps=30
    )
    segment_duration = 31 / config.fps
    scene = Scene(
        media=Media(path=chunk, duration=segment_duration), duration=segment_duration
    )
    plan = RenderPlan(
        render=config,
        scenes=[scene] * 301,
        transitions=[Transition(duration=0)] * 300,
    )

    def reuse_encoded_chunk(
        settings: Render, plan: RenderPlan, **options: object
    ) -> None:
        assert options['frame_count'] == 31
        assert settings.output is not None
        settings.output.hardlink_to(chunk)

    monkeypatch.setattr(render, 'run_render_command', reuse_encoded_chunk)
    monkeypatch.setattr(render, 'MAX_RENDER_INPUTS', 4)
    render.execute_prepared_plan(config, plan)

    expected = VideoEncoding(resolution='64x48', frame_rate=30)
    video = VideoProbe.read(output).video()
    video.validate_format(output, expected)
    validate_cadence(output, video, expected)


def test_segmented_render_preserves_title_across_segments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = Path(__file__).parent / 'fixtures' / 'render' / 'blue-circle.mp4'
    title = tmp_path / 'title.png'
    Image.new('RGBA', (160, 90), 'yellow').save(title)
    config = Render(
        inputs=[fixture],
        output=tmp_path / 'single.mp4',
        duration=6,
        seed=1,
        width=160,
        height=90,
        fps=6,
        work_scale=1,
        work_fps=6,
        start_black_duration=1,
        title_card=title,
        title_duration=1,
        title_fade=0.5,
    )
    plan = build_plan(config, [Media(path=fixture, duration=1.5)])
    plan.title_events = [
        TitleEvent(start=3, duration=1),
        TitleEvent(start=5, duration=1),
    ]
    monkeypatch.setattr(render, 'MAX_RENDER_INPUTS', 1000)
    render.execute_prepared_plan(config, plan)
    segmented = config.model_copy(update={'output': tmp_path / 'segmented.mp4'})
    monkeypatch.setattr(render, 'MAX_RENDER_INPUTS', 6)
    render.execute_prepared_plan(segmented, plan)

    assert config.output is not None and segmented.output is not None
    expected = decode_video_frames(config.output, width=160, height=90)
    actual = decode_video_frames(segmented.output, width=160, height=90)
    assert actual.shape == expected.shape
    assert actual[-1].max() <= 2
    assert expected[-1].max() <= 2
    assert np.all(actual[19:23, 45, 80, 0] > actual[19:23, 45, 80, 2])


def test_fade_duration_uses_half_longer_video() -> None:
    first = Scene(media=Media(path=Path('a.mp4'), duration=20), duration=20)
    second = Scene(media=Media(path=Path('b.mp4'), duration=10), duration=10)

    assert fade_duration(first, second) == 10


def test_fade_duration_uses_half_longer_media_for_video_and_still() -> None:
    video = Scene(media=Media(path=Path('a.mp4'), duration=20), duration=20)
    still = Scene(
        media=Media(path=Path('b.png'), duration=30, is_still=True), duration=30
    )

    assert fade_duration(video, still) == 15
    assert fade_duration(still, video) == 15


def test_fade_duration_uses_half_longer_still_for_two_stills() -> None:
    first = Scene(
        media=Media(path=Path('a.png'), duration=30, is_still=True), duration=30
    )
    second = Scene(
        media=Media(path=Path('b.png'), duration=8, is_still=True), duration=8
    )

    assert fade_duration(first, second) == 15


def test_fade_duration_is_capped_below_ffmpeg_limit() -> None:
    first = Scene(media=Media(path=Path('a.mp4'), duration=200), duration=200)
    second = Scene(media=Media(path=Path('b.mp4'), duration=10), duration=10)

    assert fade_duration(first, second) == MAX_XFADE_DURATION


def test_build_plan_is_seeded_and_avoids_immediate_repeats() -> None:
    config = Render(
        inputs=[Path('a.mp4'), Path('b.mp4')],
        output=Path('out.mp4'),
        duration=40,
        seed=1,
    )
    media = [
        Media(path=Path('a.mp4'), duration=10),
        Media(path=Path('b.mp4'), duration=10),
    ]

    plan = build_plan(config, media)
    paths = [scene.media.path for scene in plan.scenes[1:]]

    for first, second in zip(paths, paths[1:], strict=False):
        assert first != second
    for index, transition in enumerate(plan.transitions):
        assert plan.scenes[index].duration >= transition.duration
        assert plan.scenes[index + 1].duration >= transition.duration
    assert timeline_duration(plan.scenes, plan.transitions) >= 40


def test_stretch_scenes_loops_short_media_for_adjacent_fades() -> None:
    scenes = [
        Scene(media=Media(path=Path('a.mp4'), duration=30), duration=30),
        Scene(media=Media(path=Path('b.mp4'), duration=8), duration=8),
        Scene(media=Media(path=Path('c.mp4'), duration=20), duration=20),
    ]
    transitions = [Transition(duration=15), Transition(duration=10)]

    stretch_scenes_for_transitions(scenes, transitions)

    assert scenes[0].duration == 30
    assert scenes[1].duration == 25
    assert scenes[2].duration == 20


def test_build_plan_inserts_title_events_by_interval() -> None:
    config = Render(
        inputs=[Path('a.mp4')],
        output=Path('out.mp4'),
        duration=40,
        seed=1,
        title_card=Path('title.png'),
        title_interval=10,
        title_jitter=0,
    )
    media = [Media(path=Path('a.mp4'), duration=10)]

    plan = build_plan(config, media)

    assert [event.start for event in plan.title_events] == [16.0, 20.0, 30.0]
    assert [scene.media.path for scene in plan.scenes[:3]] == [
        Path('__black__'),
        Path('title.png'),
        Path('__black__'),
    ]


def test_scene_start_times_use_fade_start_offsets() -> None:
    plan = RenderPlan(
        scenes=[
            Scene(
                media=Media(path=Path('__black__'), duration=8, is_still=True),
                duration=8,
            ),
            Scene(media=Media(path=Path('a.mp4'), duration=10), duration=10),
            Scene(media=Media(path=Path('b.mp4'), duration=12), duration=12),
        ],
        transitions=[Transition(duration=4), Transition(duration=5)],
        title_events=[],
    )

    entries = [
        (start, scene.media.path.name) for start, scene in scene_start_times(plan)
    ]
    assert entries == [
        (0.0, '__black__'),
        (4, 'a.mp4'),
        (9, 'b.mp4'),
    ]


def test_title_schedule_applies_jitter_after_intro() -> None:
    config = Render(
        inputs=[Path('a.mp4')],
        output=Path('out.mp4'),
        duration=80,
        seed=1,
        title_card=Path('title.png'),
        title_interval=30,
        title_jitter=5,
    )
    rng = random.Random(1)

    events = title_schedule(config, rng, earliest_start=16)

    assert [round(event.start, 3) for event in events] == [26.344, 63.474]


def test_print_render_schedule_prints_non_black_entries_and_titles(
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = RenderPlan(
        scenes=[
            Scene(
                media=Media(path=Path('__black__'), duration=8, is_still=True),
                duration=8,
            ),
            Scene(media=Media(path=Path('a.mp4'), duration=10), duration=10),
            Scene(media=Media(path=Path('b.mp4'), duration=12), duration=12),
        ],
        transitions=[Transition(duration=4), Transition(duration=5)],
        title_events=[TitleEvent(start=11, duration=8)],
    )

    config = Render(
        inputs=[Path('a.mp4')],
        output=Path('out.mp4'),
        title_card=Path('show-title.png'),
    )

    print_render_schedule(config, plan)

    assert capsys.readouterr().out.splitlines() == [
        '0:04.000 a.mp4',
        '0:09.000 b.mp4',
        '0:11.000 show-title.png',
    ]


def test_format_time_uses_minutes_seconds_and_milliseconds() -> None:
    assert format_time(64.1434) == '1:04.143'


def test_ffmpeg_command_uses_inputs_xfade_and_title_overlay() -> None:
    config = Render(
        inputs=[Path('a.mp4'), Path('b.png')],
        output=Path('out.mp4'),
        duration=20,
        seed=1,
        title_card=Path('title.png'),
    )
    plan = RenderPlan(
        scenes=[
            Scene(
                media=Media(path=Path('__black__'), duration=4, is_still=True),
                duration=4,
            ),
            Scene(media=Media(path=Path('a.mp4'), duration=10), duration=10),
            Scene(
                media=Media(path=Path('b.png'), duration=30, is_still=True),
                duration=30,
            ),
        ],
        transitions=[Transition(duration=2), Transition(duration=5)],
        title_events=[TitleEvent(start=8, duration=8)],
    )

    command = ffmpeg_command(config, plan)
    graph = command[command.index('-filter_complex') + 1]

    assert '-y' in command
    assert '-n' not in command
    assert 'a.mp4' in command
    assert 'b.png' in command
    assert 'title.png' in command
    assert '-stream_loop' in command
    assert '-loop' in command
    assert 'scale=1280:720' in graph
    assert 'fps=30' in graph
    assert 'scale=640:360,fps=24,format=yuv420p,fade=t=out:' in graph
    assert 'xfade=transition=fade' in graph
    assert 'overlay=(W-w)/2:(H-h)/2:eof_action=pass' in graph
    assert command[command.index('-t', command.index('-movflags')) + 1] == '20.000000'
    assert command[-1] == 'out.mp4'


def test_filter_graph_maps_final_label() -> None:
    config = Render(
        inputs=[Path('a.mp4')],
        output=Path('out.mp4'),
        duration=5,
        seed=1,
    )
    plan = build_plan(config, [Media(path=Path('a.mp4'), duration=10)])

    graph, output = filter_graph(config, plan)

    assert 'scale=1280:720' in graph
    assert 'scale=640:360' in graph
    assert output == '[out]'


def test_probe_media_uses_still_duration_for_images(
    monkeypatch, tmp_path: Path
) -> None:
    image = tmp_path / 'still.png'
    image.touch()
    monkeypatch.setattr(render, 'probe_duration', lambda path: 999)

    media = render.probe_media(image, 30)

    assert media.duration == 30
    assert media.is_still


def test_render_markdown_title_card_writes_png(tmp_path: Path) -> None:
    source = tmp_path / 'title.md'
    output = tmp_path / 'title.png'
    source.write_text('# Show Title\n\n- First set\n- Second set')

    render_markdown_title_card(source, output, width=320, height=180)

    with Image.open(output) as image:
        assert image.size == (320, 180)
        assert image.format == 'PNG'


def test_render_uses_temporary_png_for_markdown_title_card(
    monkeypatch, tmp_path: Path
) -> None:
    title_card = tmp_path / 'title.md'
    title_card.write_text('# Show Title')
    input_path = tmp_path / 'input.mp4'
    input_path.touch()
    configs: list[Render] = []

    def execute_prepared_plan(config: Render, plan: RenderPlan) -> None:
        assert config.title_card is not None
        configs.append(config)
        assert config.title_card.suffix == '.png'
        assert config.title_card.exists()
        with Image.open(config.title_card) as image:
            assert image.size == (1280, 720)

    monkeypatch.setattr(render, 'execute_prepared_plan', execute_prepared_plan)
    monkeypatch.setattr(
        render,
        'probe_media',
        lambda path, duration: Media(path=path, duration=duration),
    )

    render.render(
        Render(
            inputs=[input_path],
            output=tmp_path / 'out.mp4',
            title_card=title_card,
        )
    )

    assert configs
    assert configs[0].title_card != title_card
    assert configs[0].title_card is not None
    assert not configs[0].title_card.exists()


def test_plan_toml_round_trips_render_settings_and_scenes() -> None:
    config = Render(
        inputs=[Path('a.mp4')],
        output=Path('out.mp4'),
        duration=5,
        seed=1,
    )
    plan = build_plan(config, [Media(path=Path('a.mp4'), duration=10)])

    loaded = RenderPlan.model_validate(tomllib.loads(plan_toml(plan)))

    assert loaded.render is not None
    assert loaded.render.output == Path('out.mp4').resolve()
    assert loaded.render.inputs == [Path('a.mp4').resolve()]
    assert loaded.scenes == plan.scenes


def test_render_executes_plan_input(monkeypatch, tmp_path: Path) -> None:
    config = Render(inputs=[Path('a.mp4')], output=Path('out.mp4'), duration=5, seed=1)
    plan = build_plan(config, [Media(path=Path('a.mp4'), duration=10)])
    path = tmp_path / 'show.toml'
    path.write_text(plan_toml(plan))
    executed: list[tuple[Render, RenderPlan]] = []

    monkeypatch.setattr(
        render,
        'execute_plan',
        lambda config, plan: executed.append((config, plan)),
    )

    render.render(Render(inputs=[path], output=Path('ignored.mp4')))

    executed_config, executed_plan = executed[0]
    assert executed_config.output == Path('out.mp4').resolve()
    assert executed_config.inputs == [Path('a.mp4').resolve()]
    assert executed_plan.scenes == plan.scenes


def test_plan_input_rejects_other_inputs_and_plan_flags(tmp_path: Path) -> None:
    path = tmp_path / 'show.toml'
    path.write_text('')

    with pytest.raises(SystemExit, match='only input'):
        render.render(Render(inputs=[path, Path('a.mp4')], output=Path('out.mp4')))
    with pytest.raises(SystemExit, match='cannot be used'):
        render.render(Render(inputs=[path], output=Path('out.mp4'), plan=True))


def test_plan_only_prints_toml_without_executing(
    monkeypatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    input_path = tmp_path / 'a.mp4'
    input_path.touch()
    monkeypatch.setattr(
        render,
        'probe_media',
        lambda path, duration: Media(path=path, duration=duration),
    )
    monkeypatch.setattr(
        render,
        'execute_plan',
        lambda config, plan: pytest.fail('plan-only must not execute'),
    )

    render.render(Render(inputs=[input_path], output=Path('out.mp4'), plan_only=True))

    assert '[render]' in capsys.readouterr().out


def test_plan_prints_toml_before_executing(
    monkeypatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    input_path = tmp_path / 'a.mp4'
    input_path.touch()
    executed: list[RenderPlan] = []
    monkeypatch.setattr(
        render,
        'probe_media',
        lambda path, duration: Media(path=path, duration=duration),
    )
    monkeypatch.setattr(
        render,
        'execute_plan',
        lambda config, plan: executed.append(plan),
    )

    render.render(Render(inputs=[input_path], output=Path('out.mp4'), plan=True))

    assert '[render]' in capsys.readouterr().out
    assert executed


def test_cli_accepts_plan_aliases() -> None:
    plan = tyro.cli(
        Render,
        args=['--inputs', 'a.mp4', '--output', 'out.mp4', '-p'],
    )
    plan_only = tyro.cli(
        Render,
        args=['--inputs', 'a.mp4', '--output', 'out.mp4', '-P'],
    )

    assert plan.plan
    assert plan_only.plan_only


def test_cli_accepts_plan_input_without_output() -> None:
    config = tyro.cli(Render, args=['--inputs', 'show.toml'])

    assert config.output is None


def test_render_visual_bed_regression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Pin BASIC layout: optional RAQM availability changes glyph spacing and
    # must not change the reference for this composition regression.
    monkeypatch.setattr(ImageFont.core, 'HAVE_RAQM', False)
    fixtures = Path(__file__).parent / 'fixtures' / 'render'
    output = tmp_path / 'visual-bed.mp4'
    expected = Path(__file__).parent / 'test_render' / 'test_render_visual_bed.mp4'

    render_test_visual_bed(fixtures, output)

    expected_frames = decode_video_frames(expected, width=160, height=90)
    actual_frames = decode_video_frames(output, width=160, height=90)
    assert actual_frames.shape == expected_frames.shape
    assert actual_frames[0].max() <= 2
    assert actual_frames[-1].max() <= 2
    assert np.abs(actual_frames.astype(int) - expected_frames.astype(int)).mean() < 0.5


def render_test_visual_bed(fixtures: Path, output: Path) -> None:
    render.render(
        visual_bed_config(
            fixtures=fixtures,
            output=output,
        )
    )


def visual_bed_config(fixtures: Path, output: Path) -> Render:
    return Render(
        inputs=[
            fixtures / 'blue-circle.mp4',
            fixtures / 'red-diamond.mp4',
        ],
        output=output,
        duration=6,
        seed=1,
        title_card=fixtures / 'title.md',
        width=160,
        height=90,
        fps=6,
        start_black_duration=1,
        title_duration=1,
        title_fade=0.5,
        title_interval=999,
        title_jitter=0,
    )


def decode_video_frames(path: Path, *, width: int, height: int) -> np.ndarray:
    result = sp.run(
        [
            'ffmpeg',
            '-hide_banner',
            '-loglevel',
            'error',
            '-i',
            path.as_posix(),
            '-f',
            'rawvideo',
            '-pix_fmt',
            'rgb24',
            '-',
        ],
        check=True,
        stdout=sp.PIPE,
    )
    return np.frombuffer(result.stdout, dtype=np.uint8).reshape((-1, height, width, 3))
