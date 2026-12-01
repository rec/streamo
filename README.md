# 🚰 `streamo`: Stream audio to all services 🚰

streamO sends a stereo audio-device pair, or a local recs audio subscription,
to a live-streaming destination. It
combines audio with a looping visual bed, title cards, participant photos, and
an optional local HDMI display, or publishes audio-only to Icecast.

Start with the [operator guide](doc/streamo.md) for installation, configuration,
preview, show control, uploads, authorization, and media preparation.
Copy an example for [Twitch](examples/twitch.toml),
[generic RTMPS](examples/generic-rtmps.toml), or [Icecast](examples/icecast.toml).

```bash
uv sync
uv run streamo --help
uv run streamo daemon preview --config ~/.config/streamo/config.toml
```

Requires Python 3.13+, FFmpeg, FFprobe, an audio input device or recs, and FFplay for
preview or local display. Live operation uses the same configuration:
`uv run streamo --config ~/.config/streamo/config.toml`.

See the [feature plan](plan/features.md) for remaining work.

Run `uv run pytest` for parallel unit tests. It uses four workers and keeps
each test file in one worker. Run `uv run pytest -n 0` to reproduce a failure
serially.
