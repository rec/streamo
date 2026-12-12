# streamO operator guide

streamO publishes stereo audio from a device or local recs. Video streams can
combine a looping movie with title cards, audience photos, and closing credits.

## Set up and preview

Install Python 3.13+, FFmpeg, FFprobe, and FFplay for preview or HDMI. Run
`uv sync` and copy a configuration to `~/.config/streamo/config.toml`:
[Twitch](../examples/twitch.toml), [generic RTMPS](../examples/generic-rtmps.toml),
or [Icecast](../examples/icecast.toml). Keep stream keys, passwords, and OAuth
credentials private. Relative media and credential paths resolve from the
config file's directory.

For direct capture, `device_name` defaults to `"X18"`, `channel` to `17`
(capturing channels 17 and 18), and `sample_rate` to 48 kHz. Set the device and
first channel explicitly if your routing differs. Capture and encoding rates
are separate. Settings with units accept values such as `"500ms"`, `"48kHz"`,
`"30fps"`, and `"160kbps"`.

```bash
uv run streamo preflight
uv run streamo daemon validate
uv run streamo daemon preview
```

Preflight checks local readiness. `--probe-device` opens the selected hardware
input briefly, so use it when the device is free. `--probe-remote` checks
supported provider APIs and may refresh credentials. Preview plays locally
without contacting the streaming provider. A configured photo feed still polls.

Video configurations require a readable `video` file. By default, the movie
must match the output dimensions and constant frame rate. `daemon validate`
checks every frame. With `allow_scaling = true`, streamO checks for a video
stream and lets FFmpeg convert it live without a full cadence check. Keep
the movie available and unchanged throughout playback, including retries.

## Start and stop

Run `uv run streamo` for foreground publishing. Use `--config PATH` for another
config file. On a showCo-managed Pi, use showCo to start the broadcast. The
managed Linux service (`daemon install --manual`) starts only when requested
and needs current showCo authorization and fresh audio from the recs daemon.
showCo handles managed recovery.

A standalone `streamo daemon install` uses the platform's normal service
lifecycle and can start publishing on installation or boot. The daemon commands
are `start`, `stop`, `restart`, `status`, and `uninstall`.

Video streams enable `local_display` by default. On Linux this uses FFplay with
SDL KMSDRM and requires access to `/dev/dri`, typically through the `video`
group. Check HDMI playback separately from delivery to viewers.

## Audio from recs

Enable audio forwarding in recs with `--forward-audio`, then add:

```toml
[recs_input]
daemon = true
source = "X18"
channels = [17, 18]
```

Omit top-level `device_name`, `channel`, and `sample_rate`. Use the source
name reported by recs and two distinct one-based physical channels in
left/right order. Linux ALSA sources can still match after card renumbering
if the hardware match is unique. Each source permits one subscriber. For
standalone use, `instance = 1234` selects a specific recs process instead of
the daemon. Only daemon selection can reconnect to a replacement process.

Publishing waits up to 30 seconds for fresh recs audio. Silent captured audio
counts as ready. After startup, an intentional pause or mic mute produces
silence. Unexpected loss produces silence during reconnection for up to 30
seconds, then ends the broadcast. Resume uses current audio. A source sample
rate change may rebuild the encoder in standalone mode.

## Destinations and authorization

| Destination | Protocols |
| --- | --- |
| Twitch, Facebook, LinkedIn | RTMP, RTMPS |
| YouTube | RTMP, RTMPS, HLS push |
| Kick | RTMPS |
| Vimeo | RTMP, RTMPS, SRT |
| Icecast | Icecast (audio only) |
| Custom | RTMP, RTMPS, SRT, HLS push, Icecast |

Keep RTMP stream keys in `stream_key`. HLS push uses an `upload_url` containing
`{stream_key}`. YouTube HLS needs one-to-four-second segments, AAC audio, and
H.264 or HEVC video. Icecast needs a mountpoint starting with `/` and source
credentials. The examples show complete encoding sections.

Twitch defaults to 720p30 H.264 at 2.5 Mbps and stereo AAC at 48 kHz and
160 kbps. To verify Twitch live status, set `client_id`, `access_token`, and
`broadcaster_id` in `[streaming_service]`. With only a stream key, remove all
three API placeholders from the example or metadata setup will fail.

For YouTube OAuth, enable the YouTube Data API and download Desktop OAuth
client secrets. For Kick, register `http://127.0.0.1:8765/` as the callback
and put `client_id` and `client_secret` in a private TOML file.

```bash
uv run streamo auth youtube --client-secrets client-secret.json
uv run streamo auth kick --client-secrets kick-client.toml
```

Set `streaming_service.credentials` to the generated `youtube-auth.toml` or
`kick-auth.toml` under `~/.config/streamo/`. YouTube needs an existing
`stream_id` and `broadcast_id`. Kick needs the channel slug in
`streaming_service.channel`. To authorize from a computer without a browser,
tunnel the callback port with `ssh -L 8765:127.0.0.1:8765 target` and use
`--no-browser --callback-port 8765`.

## Check a live show

Check the stereo pair and composition in preview, then check the actual
broadcast at the destination. For Twitch, `publishing` means the encoder is
sending output and live status is unconfirmed. `streaming` or `muted` requires
a fresh Twitch confirmation for that channel. Another encoder on the same
channel can also make it appear live. Missing API credentials leave it unverified.
`bandwidth_test = true` makes the session a test instead of a public broadcast.

showCo reports Twitch errors, lost audio, stalls and retries. The log records
encoder failures and resumed output separately from provider health queries.
showCo can read saved startup errors after streamO exits. On suspected Twitch
connection failures, streamO tries up to two independent internet addresses.
Firewalls can block both probes.

Service logs include FFmpeg output with ingest credentials redacted:

| Platform | Log |
| --- | --- |
| Linux | `~/.local/state/streamo/streamo.log` |
| macOS | `~/Library/Logs/streamo/streamo.log` |
| Windows | `%LOCALAPPDATA%/streamo/logs/streamo.log` |

Publishing ends an encoder attempt after 45 seconds without initial output
(or the managed startup timeout) or 30 seconds without further progress.
The default 10-second stall warning gives earlier notice.
Standalone publishing can retry unexpected encoder exits and stalls with
`recover_publish = true`. Stops cancel pending retries. Check the log for the
original failure if the encoder repeatedly exits. Audio dropped during an
outage is counted and playback resumes at the live edge.

## Titles, photos, and credits

Video overlays are enabled by default. Windows video requires
`live_overlays = false`. On other platforms set this before
startup to disable them and photo-feed polling. Set `title_card` to show an
image at startup and at `title_interval` (180 seconds by default). The default
title lasts eight seconds, including two-second fades. Use
`overlay_resolution` for title and slate sizing and `overlay_frame_rate`
for the animation rate (10 fps by default).

To rotate photos, set `image_interval` above the appearance duration. Photos
slowly zoom and pan by default. With no custom transform list, the default
appearance lasts 20 seconds, including a 12-second fade in and a four-second
fade out, and peaks at `default_opacity = 0.6`. `image_dir` lists trusted
folders. New photos get priority. Set `image_dir_weights` to rebalance folders.

Custom transforms replace `image_duration`, `image_fade`, and
`image_fade_out`. Each duration is the time to reach that transform from the
previous one. The first holds its starting state for its duration. Zero
applies a transform immediately. The total must be shorter than `image_interval`.
Offsets are pixels right and down from screen center, rotation is clockwise
in radians, and zoom above 1 can crop the photo. Omitted opacity defaults to
0 on the first and last entries and to `default_opacity` in between.

```toml
image_interval = 30.0

[[image_transforms]]
duration = 0.0

[[image_transforms]]
duration = 12.0
offset = [100, -20]
zoom = 3.0

[[image_transforms]]
duration = 4.0
offset = [100, -20]
zoom = 3.0
```

The slate freezes photo and title timing. Photo controls and review require
the local streamO control client. The current showCo UI lacks these controls.

The default credits say “Thank you for watching.” Override them with
`[[closing_credits.pages]]`, specifying `text` or `image` and
`visible_seconds`, `fade_in_seconds`, and `fade_out_seconds` for each page.
The closing sequence fades the broadcast to black and silence, then stops it.
The local room mix is independent.

### Audience uploads

Set `image_approval_required = true` to hold uploads for review. Incoming
files and decisions live in `incoming/` under
the first trusted image directory. Keep that inbox outside the trusted list.
Earlier filename-only approvals need fresh review. Replacing a photo with
different content invalidates its decision.

On the streamO computer with a graphical desktop, run `uv run python` while
the stream or preview is running. List photos and replace `incoming/photo.jpg`
with one of the returned IDs.

```python
from base64 import b64decode
from io import BytesIO
from PIL import Image
from reccy.protocol.rpc import Client
from streamo.config import Streamo

client = Client(Streamo.model_construct().control_endpoint)
client.call('image_queue')
photo = client.call('image_preview', id='incoming/photo.jpg')
Image.open(BytesIO(b64decode(photo['data_url'].split(',')[1]))).show()
```

After inspecting the preview, enter the following command using `approved`
or `rejected`. If the file changed, preview it again.

```python
client.call('image_review', id=photo['id'], revision=photo['revision'], decision='approved')
```

The deployment scripts target the `ax` account. The copy script sets
`ax:ax` ownership. The Virtualmin script edits that user's PHP-FPM pool
and uses `/home/ax/streamo-image-data`. On another host, install
`web/foto.php` and configure the pool manually. For the `ax` host, use
`scripts/copy-server.sh USER@HOST:DESTINATION` (add `--dry-run` to inspect
the transfer). Configure the PHP-FPM pool with a private, writable
`STREAMO_IMAGE_DATA_DIR` outside the document root and a random
`STREAMO_IMAGE_TOKEN` of at least 20 characters. PHP needs `fileinfo` and
must allow uploads of at least 8 MiB.
On Virtualmin, run `scripts/set-secret.sh` as root to enter the token privately.

```toml
image_interval = 30.0

[image_feed]
url = "https://example.com/foto.php"
token = "replace-with-the-room-token"
```

Share the page with attendees using `?token=ROOM_TOKEN` in the URL. Anyone
with that URL can upload. Use an empty data directory and a new token for
the next show. Changing the token alone resets the local cursor and fetches
old server photos again. A damaged manifest or orphan JPEG stops uploads.
Preserve the old directory and switch to a fresh directory and token.

## Prepare a visual bed

Use `uv run python -m scripts.preview_loops videos/*.mp4` to review loop
points and `scripts.auto_loop` to find clips that may need a forward/backward
loop. These two tools can move accepted loops to `loops/` and their source
files to `originals/`. Use `scripts.loop_videos` to keep originals in place
or `scripts.reencode_videos` to prepare smaller sources. Keep loop sources,
`loops/` and `originals/` on the same filesystem with hard links enabled.
If interrupted, check both folders. Keep the original and move any incomplete
pair aside before retrying. Existing destinations are never overwritten.
Reversal buffers all decoded frames. A minute of 1080p30 can need over
5 GiB, so use short clips.

```bash
uv run python -m scripts.render \
  --inputs a-looped.mp4 b-looped.mp4 still.png \
  --output visual-bed.mp4 \
  --width 1280 --height 720 --fps 30 \
  --duration 1h --seed 1234 --title-card title.md
```

The renderer crossfades between randomly selected scenes, animates stills,
and can overlay an image or Markdown title. It begins and ends on black by
default. Match render resolution and frame rate to the live output settings.

Add `--plan-only > visual-bed.toml` to save a repeatable plan without rendering.
`--plan` also renders and mixes the schedule or progress into stdout.
Run a saved plan as the sole input with
`uv run python -m scripts.render --inputs visual-bed.toml`. Edits to a
saved plan can use paths relative to its directory. Choose a new output
path if the target already exists.
