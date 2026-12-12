# Set up and preview

Install uv, Python 3.13 or later, FFmpeg, FFprobe and FFplay. From the
streamO checkout, install the project and activate its environment.

```bash
uv sync --no-editable
source .venv/bin/activate
```

On Windows, activate with `.venv\Scripts\Activate.ps1` in PowerShell.

Save this as `~/.config/streamo/config.toml`. Replace the key with your
Twitch stream key and keep the file private. Put a 1280×720 movie with a
constant 30 fps beside it as `visual-bed.mp4`. Relative paths start at
the config directory.

```toml
video = "visual-bed.mp4"

[streaming_service.ingest]
stream_key = "your-twitch-stream-key"
```

The default input is X18 channels 17 and 18 at 48 kHz. For another device,
set `device_name` and `channel` (the first channel, counting from 1)
above the first table. On Windows also set `live_overlays = false` there.

```bash
streamo preflight
streamo daemon validate
streamo daemon preview
```

Listen for both channels and check the picture. Preview stays off air but
still fetches photos if you enable an upload feed. Stop with Ctrl+C.
If the video size or frame rate differs, [prepare a matching movie](video.md)
or set `allow_scaling = true` for live conversion.
