# streamO operator guide

streamO captures one stereo pair from an audio device, or receives it from local
recs, and publishes it through
FFmpeg to a live-streaming destination. A video stream combines the audio with
a looping visual bed and optional title and participant-image overlays. Icecast
streams are audio-only.

Use the local preview before publishing. During a show, control clients can mute,
stop, submit images, and read audio, FFmpeg, and provider health. Audio capture
retries after device failures and drops old audio when FFmpeg falls behind,
reporting those problems through status. No backup ingest or failover is provided.

## Audio from recs

When recs already owns the audio device, streamO can subscribe without opening
the hardware a second time. Add this to the normal streamO configuration:

```toml
[recs_input]
daemon = true
source = "X18"
channels = [17, 18]
```

Choose exactly one target: `daemon = true`, or `instance = 1234` for a specific
running recs PID. A PID selection is pinned to that instance's identity and will
not silently attach to a replacement process. The daemon selection can reconnect
to a restarted daemon. `source` is the exact recs device key, and `channels` is
two distinct one-based physical channel numbers, in left/right order.

Omit top-level `device_name`, `channel`, and `sample_rate` in this mode. They
cannot be combined with `recs_input`. The selected recs must already have audio
forwarding enabled with `--forward-audio`. Only one subscriber may use each
source. streamO never enables forwarding, changes recs settings, starts recs,
or falls back to opening a device itself.

The native input sample rate is negotiated with recs. FFmpeg resamples to the
configured service encoding's audio rate. A native rate change rebuilds the
encoder before accepting audio at the new rate, which can interrupt publishing.
Until the input rate is known, startup silence uses the service encoding rate.

Quiet audio is forwarded continuously, regardless of recs' file-writing silence
threshold. streamO's existing mute, closing fade, and meters apply to this input.
An intentional recs pause or microphone mute produces silence until resumed.
Unexpected input loss produces paced silence while streamO reconnects, for at
most 30 seconds; after that the broadcast fails, even with `recover_publish`
enabled. Resume starts at the live edge, without replaying disconnected audio.

The receiver retains at most 100 ms of audio, independent of packet size, and
batches queued packets for each encoder update. It discards audio older than
250 ms before writing it into FFmpeg. On Linux, the encoder pipe holds at most
1 MiB (2.73 seconds of stereo float PCM at 48 kHz), allowing bounded buffering
during ingest startup and video processing. This pipe is separate from the
receiver's freshness limit. PCM probing is minimized because its format is
already known. Overlay frames follow a fixed schedule and catch up after a
blocked write, keeping their media clock aligned with live audio. A slow encoder
cannot block recs or grow an unlimited backlog. Status includes `audio_input`
with source, channel order, rate, capture clock, connection health, and
intentional-pause state.
Existing dropped-frame and audio-error status also applies.

Preflight inspects capabilities, instance identity, source availability, channel
limits, and local endpoint permissions. It neither subscribes nor probes hardware,
even with `--probe-device`. A busy subscription or intentional pause is reported
as a warning. Preflight does not establish end-to-end audio or provider readiness.

## Start here

streamO needs Python 3.13 or later, FFmpeg, FFprobe, an audio input device, and
FFplay for preview. Install the project environment with:

```bash
uv sync
```

Create `~/.config/streamo/config.toml`. This Twitch configuration is a useful
starting point:

```toml
video = "visual-bed.mp4"

[streaming_service.ingest]
stream_key = "replace-with-stream-key"
```

Replace the movie path and stream key with your own values. The stream key is
the secret that authorizes publishing to your Twitch account; it cannot have a
shared default. The `ingest` section means the destination server and its key.
Twitch's server address and protocol are filled in automatically.
`encoding` means how the picture and sound are compressed: Twitch defaults to
1280x720 H.264 video at 30 fps and 2.5 Mbps, with two-second keyframes, plus
48 kHz stereo AAC audio at 160 kbps, in an FLV container. These settings can be
overridden individually; see [the full example](../examples/twitch.toml).

`device_name` selects the audio input device and defaults to `"X18"`.
`channel` is one-based and selects the first channel in the stereo pair; its
default, `17`, captures channels 17 and 18. Set both explicitly for a different
device or USB routing. These defaults do not select the computer's microphone.
The service choice defaults to `"twitch"` when `streaming_service.service` is
omitted. For Twitch, only `streaming_service.ingest.stream_key` needs to be
supplied; the other publishing settings have defaults.
`video` is required whenever the encoding profile contains
a video section. Relative media, image-directory, and provider-credential paths
resolve from the configuration file’s directory. `~` expands to the user’s home
directory, including for credential files.

Run streamO with the default configuration:

```bash
uv run streamo
```

Use another configuration file when needed:

```bash
uv run streamo --config config.toml
```

Before a show, preview the local composition without contacting the destination:

```bash
uv run streamo daemon preview --config ~/.config/streamo/config.toml
```

Preview uses FFplay without loading provider credentials or calling provider APIs.
The configured participant-image feed still polls when enabled.
Close its window or send the `stop` control command to end it.

## Configuration

The top-level settings control capture and the working format for overlays.
The nested encoding settings control the published stream. Set both sets of
audio values when they should agree. Overlay dimensions and frame rate affect
the overlays only; the base video retains the published resolution and frame rate.
Local media must be readable before any provider preparation begins. Timings must
be finite, and working dimensions must be positive.

Unit-bearing settings accept Pint quantities: for example, `"500ms"` for a
duration, `"48kHz"` for a sample rate, `"30fps"` for a frame rate,
`"160kbps"` for a bitrate, and `"-60dB"` for an audio level. Resolution
dimensions can include pixel units, as in `"1280px x 720px"`. Plain numbers
remain valid in the field's named unit: seconds for durations, milliseconds
for `latency_ms`, kilobits per second for `max_bitrate_kbps`, and bits per
second for encoding bitrates. Existing FFmpeg bitrate shorthand such as
`"160k"` remains accepted in encoding profiles.

| Field | Default | Purpose |
| --- | --- | --- |
| `sample_rate` | `48000` | Audio capture sample rate, up to 192000 Hz |
| `video` | none | Looping visual-bed file |
| `allow_scaling` | `false` | Allow FFmpeg to resize the movie and convert its frame rate live |
| `overlay_resolution` | `"640x360"` | Overlay working resolution, up to 1920x1080 |
| `overlay_frame_rate` | `10` | Overlay working frame rate, up to 60 fps |
| `live_overlays` | `true` | Enable titles, participant images and slate; startup-only |
| `title_card` | none | Title-card image |
| `title_interval` | `180.0` | Seconds between title-card appearances |
| `title_duration` | `8.0` | Seconds the title card remains visible |
| `title_fade` | `2.0` | Fade-in and fade-out duration, in seconds |
| `local_display` | `true` | Show the composed program on local HDMI |
| `image_dir` | `["images"]` | Trusted image directories, in selection order |
| `image_dir_weights` | descending to `1` | Comma-separated or integer-list directory weights; repeats the final weight |
| `image_approval_required` | `false` | Hold unreviewed internet images for approval |
| `image_interval` | `0.0` | Seconds between participant images; zero disables them |
| `image_duration` | `20.0` | Total seconds each participant image is visible, including fades |
| `image_fade` | `12.0` | Participant-image fade-in duration, in seconds |
| `image_fade_out` | `4.0` | Participant-image fade-out duration, in seconds |
| `current_session_image_weight` | `3` | Current-session images per older image |

Encoding settings default to FLV and stereo AAC audio at 48 kHz and 160 kbps.
Twitch also supplies the video defaults described above. Other video services
need a video section; an empty section selects the H.264 video defaults.
Audio codecs are `aac`, `mp3`, `opus`, and `vorbis`.
Encoded video is limited to 3840x2160 at 60 fps.
Video codecs are `h264`, `hevc`, and `av1`. Valid audio/container pairs are
AAC/ADTS, AAC or MP3/FLV, MP3/MP3, AAC, MP3, or Opus/MPEG-TS, and Opus or
Vorbis/Ogg. `pixel_format` defaults to `"yuv420p"`.

MP3, ADTS, and Ogg are audio-only with the supported codecs.

Keep stream keys, passwords, API tokens, and OAuth credential files private.
Do not commit them.

Ready-to-copy configurations are available for [Twitch](../examples/twitch.toml),
[a generic RTMPS service](../examples/generic-rtmps.toml), and
[Icecast](../examples/icecast.toml).

## Destinations

| Service | Allowed protocols | Video |
| --- | --- | --- |
| Twitch | RTMP, RTMPS | required |
| YouTube | RTMP, RTMPS, HLS push | required |
| Facebook | RTMP, RTMPS | required |
| Kick | RTMPS | required |
| Vimeo | RTMP, RTMPS, SRT | required |
| LinkedIn | RTMP, RTMPS | required |
| Icecast | Icecast | not used |
| Custom | RTMP, RTMPS, SRT, HLS push, Icecast | optional |

RTMP and RTMPS use the FLV container. Keep the stream key in `stream_key` and
out of `server_url`. Backup URL/key settings are rejected. SRT and HLS push use MPEG-TS. An HLS `upload_url` must
contain `{stream_key}`, which streamO substitutes while starting FFmpeg.
YouTube HLS requires a one-to-four-second segment duration, AAC audio, and
H.264 or HEVC video. SRT uses `url`, optional `passphrase`, and `latency_ms`
(default 120). HLS uses `upload_url`, `stream_key`, and `segment_duration`.

Icecast is audio-only. Its ingest settings use an `icecast://` server URL, a
mountpoint beginning with `/`, source username and password, and optional TLS.
Use one of AAC/ADTS, MP3/MP3, Opus/Ogg, or Vorbis/Ogg.

For Twitch, provider API operations need `client_id`, `access_token`, and
`broadcaster_id`. `sender_id` and `moderator_id` default to the broadcaster ID.
Facebook, Vimeo, LinkedIn, and Icecast publish through the configured ingest
only. Their service models have no provider API credentials or control fields.

YouTube can use direct ingest, or OAuth credentials plus an existing
`stream_id` and `broadcast_id`. With OAuth, streamO updates metadata, binds the
broadcast to the stream, and obtains the ingest address. `auto_start` and
`auto_stop` default to `true`. streamO does not create the stream or broadcast.

Kick can use direct RTMPS ingest, or OAuth credentials and a channel slug. With
OAuth, streamO updates the channel and retrieves its RTMPS URL and stream key.
Its nested `channel` is the provider slug; the top-level `channel` remains the
one-based audio input number. Metadata `category` is a name for Twitch and a
numeric ID for YouTube or Kick. Other adapters publish ingest only and reject
provider-specific control commands.

## Service operation

Check readiness before starting a show:

```bash
uv run streamo preflight --config ~/.config/streamo/config.toml
```

Run `streamo daemon validate --config PATH` before installing the service.
With `allow_scaling = false`, the movie must match the configured output size
and have the exact constant output frame rate. Validation decodes every movie
frame to verify its dimensions and timing. showCo runs this check on the Pi
before changing the service. Normal startup checks the stream metadata only.

Preflight prints JSON containing `ok` and a list of checks, each with a `name`,
`status` (`pass`, `fail`, `warning`, or `skipped`), and `detail`. Its exit code is
one when any check fails, otherwise zero. Warnings and skipped checks do not
mean that readiness has been established.

The default checks inspect the selected device and stereo pair, capture-format
support, FFmpeg encoders, video and title-card properties, image-storage access,
and local-display prerequisites. Storage checking briefly creates and removes a
temporary file in the directory or its nearest existing ancestor. Preflight
does not start the daemon, open an audio stream, or contact a provider by default.

`--probe-device` additionally opens and closes the input without starting
capture; it can compete with an already running audio stream. `--probe-remote`
queries provider health for supported Twitch/YouTube/Kick configurations. That probe
may refresh OAuth credentials, including writing a rotated Kick refresh token,
but never prepares a stream or changes metadata. Other configurations report
the provider probe as skipped. Successful health access does not prove publish
permissions or delivery to viewers.

A controller can request `preflight` with empty RPC parameters to get the same
local report for the running configuration. Probes are available through the CLI
only. Actual audio signal quality, SDL KMSDRM playback, and destination delivery
still need an operational check.

Install streamO as a background service with the configuration it should run:

```bash
uv run streamo daemon install --config ~/.config/streamo/config.toml
uv run streamo daemon start
uv run streamo daemon status
uv run streamo daemon stop
uv run streamo daemon restart
uv run streamo daemon uninstall
```

Video streams can show the already-composed program on a local HDMI display.
This is enabled by default through `local_display = true`; it does not change
the remote stream. It is ignored for audio-only streams. On a Pi, the service
account normally needs access to `/dev/dri`, usually through the `video` group.
The player uses SDL KMSDRM without a desktop session and receives the already
encoded program over loopback-only MPEG-TS. A failed player retries after five
seconds while HDMI remains connected; `status.local_display` reports whether it
is requested, connected, playing, or failing. On non-Linux hosts it reports that
automatic display requires Linux DRM. Inspect the service
with `systemctl cat streamo` and device permissions with `ls -l /dev/dri`. Confirm
the actual FFplay build and HDMI hot-plug behaviour on the target.

For each show, confirm the selected stereo pair, preview the visual bed and
overlays, then verify the encoded resolution and frame rate at the destination.
After starting, check audio levels, output bitrate, and provider health through
the `status` control command.

## Show control

streamO uses reccy's JSON Lines RPC transport. Its configuration is TOML, but
each control message is one JSON object followed by a newline. Begin with:

```json
{"type": "hello", "role": "show-control", "version": 1}
```

Then send requests in this form:

```json
{"type": "request", "command": "status", "params": {}}
{"type": "request", "command": "mute", "params": {}}
{"type": "request", "command": "unmute", "params": {}}
{"type": "request", "command": "stop", "params": {}}
{"type": "request", "command": "close_start", "params": {"operation_id": "unique-show-id"}}
{"type": "request", "command": "ping", "params": {}}
{"type": "request", "command": "image", "params": {"urls": ["file:///tmp/guest.png"]}}
{"type": "request", "command": "remove_last_image", "params": {}}
```

The server returns a raw JSON result or an error object. `image` accepts one or
more `file:`, HTTP, or HTTPS URLs and publishes valid images into the incoming inbox
with atomic publication of each file after the entire batch validates. A failed
validation publishes nothing; a publication error rolls back files from that batch.

`close_start` starts the closing-credits sequence for a live video stream and
returns its operation ID. A second request while closing is rejected. The
`status.closing` object reports its ID, state, page, timing, black interval, and
error. A control connection may reconnect and observe that operation without
starting another. Once the final two seconds of black and silence have been
encoded, streamO stops the broadcast but keeps its control endpoint available
for the completion report. `stop` still ends the service immediately. If
streamO restarts during credits, the saved operation reports `failed` with an
uncertain broadcast outcome rather than pretending the closing sequence finished.

For a video stream with overlays, the default is one card reading “Thank you”
and “for watching” on separate lines. showCo's closing action uses these same
streamO credits. To replace the default, configure pages in streamO:

```toml
[closing_credits]
audio_fade_curve = "linear" # or "equal_power"

[[closing_credits.pages]]
text = "Performers and guests"
visible_seconds = 3
fade_in_seconds = 1
fade_out_seconds = 1

[[closing_credits.pages]]
image = "final-card.png"
visible_seconds = 3
fade_in_seconds = 1
fade_out_seconds = 1
```

Each page has exactly one text or image source. Media and text are checked
before the broadcast starts. Each page fades in, remains visible, then fades
out. The program audio reaches silence two seconds after the final
page; video reaches black at the same point and remains black and silent for
two more seconds. The local room mix is independent of this fade.
Each image is limited to 8 MiB and 2048 pixels per side. Supported formats are
GIF, JPEG, PNG, and WebP.

`status` reports audio levels and timing, FFmpeg state and bitrate, mute state,
the service, a secret-free ingest hostname, adapter capabilities, and
`remote_health`. Status reads local cached state and never waits for a provider
request. Health refreshes every 30 seconds, with `remote_health_error` and
`remote_health_updated_at` (Unix seconds) distinguishing failures and stale data.
Adapters without a health API report `null`.
For Twitch, `publishing` means encoder output is advancing but a live broadcast
has not been confirmed. `streaming` or `muted` requires a successful, fresh
[Get Streams](https://dev.twitch.tv/docs/api/reference/#get-streams) response
identifying the configured broadcaster as live. Offline responses, failed
queries, and confirmations older than 90 seconds return the state to `publishing`.
Each encoder attempt requires a new confirmation. The `twitch_unconfirmed`
warning records the condition, and showCo displays its explanation while keeping
Stop available.

Verification uses the existing Twitch `client_id`, `access_token`, and
`broadcaster_id` settings. Without them, remote health is `unverified` with a
configuration explanation. Bandwidth-test mode reports `testing`, never a
confirmed public broadcast. Neither condition stops the encoder automatically.

Twitch connection failures distinguish hostname resolution, timeout, unreachable
route, refusal, reset, and TLS errors. After a network connection failure, streamO
checks TCP connectivity to `1.1.1.1:443` and, if needed, `8.8.8.8:53`, with a
two-second timeout per check. Numeric destinations keep these checks independent
of DNS. A successful check reports that general internet connectivity is available
despite the Twitch failure. If both fail, status reports no internet connectivity
detected; this does not establish that the local network is down, and firewalls
can block these checks. Authentication and permission rejections are reported
separately and do not trigger connectivity checks.

The checks run in the failed connection path, not during status reads. API errors
and recognized ingest failures reach status and incident history without raw API
response bodies or publish URLs. Successful recovery clears the current error
while retaining failure history. Background health query failures, including
connectivity results, are written to the service log at warning level; recovery
is logged at info level. Unchanged repeated results do not produce duplicate
log entries. If streamO exits during startup, showCo reads
the last failure from its existing saved status file and labels it as the last
failure; an intentionally stopped service still reports stopped.
`local_display.error` also creates an incident when player playback fails.

`audio_error` reports a current problem; `audio_last_error`, `audio_error_count`,
and `audio_dropped_frames` retain the history after recovery. Capture retries
unavailable devices every five seconds and inactive capture after one second.
Controllers should monitor these fields as well as `last_audio_at`, rather than
treating a running FFmpeg process as proof of healthy audio. An FFmpeg process
exit is reported as failure. Set `recover_publish = true` to keep the session
alive and retry unexpected encoder exits, including exit code zero. Recovery is
disabled by default and does not apply to preview. Retry delays are 1, 2, 5, 10,
then 30 seconds indefinitely; 60 seconds of advancing output progress resets
the delay. Mute state, capture, image history, and control access survive retries.
Audio that cannot be delivered is discarded and counted, not replayed later.

Status includes `publish_requested`, `encoder_attempts`, `next_retry_at` (Unix
seconds), `publish_error`, `last_publish_error`, and `last_output_progress_at`.
`starting` means the encoder has not yet reported advancing output; `recovering`
means a retry is pending. Local progress marks encoding as resumed, not confirmed
delivery. Stop cancels pending retries.

The provider is prepared once per session. Recovery reuses that destination and
does not change remote auto-stop settings; an ended broadcast can still require
operator intervention. Initial configuration, media, and authorization failures
are not replayed. Temporary encoder-launch resource errors retry; missing or
inaccessible executables fail. The service manager supervises the application,
while streamO owns these encoder retries.

### Incident history and warnings

The `incidents` RPC returns the latest 100 incident/recovery events from the
current process. Request events after the last sequence number you received:

```json
{"type": "request", "command": "incidents", "params": {"after": 12}}
```

The response contains `events`, `oldest_sequence`, `latest_sequence`, and
`history_lost`. Each event includes a sequence, Unix timestamp, component,
`incident` or `recovery` state, explanation, and cumulative dropped-audio count.
Repeated polling does not create events. `history_lost` reports an expired cursor
or one beyond the current sequence. History is in memory; after an application
restart, clients should reset their cursor to zero. This is not a persistent
show log.

FFmpeg encoder output, including progress lines, is written to reccy's service
log with ingest credentials redacted. Programs can read the log at
`~/Library/Logs/streamo/streamo.log` on macOS or
`~/.local/state/streamo/streamo.log` on Linux. On Windows it is
`%LOCALAPPDATA%/streamo/logs/streamo.log`. reccy rotates these logs.

Status includes active `warnings` and the latest `incident_sequence`. Audio
errors, drops, encoder failures, and provider-query failures produce transitions.
Provider health becomes stale after 90 seconds without a completed query;
freshness and query success are reported separately.

Configure sustained-signal warnings with this optional TOML section:

```toml
[health_warnings]
silence_seconds = 0.0
silence_level_db = -60.0
clipping_seconds = 2.0
output_stall_seconds = 10.0
```

These are the defaults. Zero disables the corresponding duration-based warning.
Silence is disabled by default and suppressed while muted. It requires both
channels at or below the threshold; clipping uses the captured peak indication.
Stale audio does not count as sustained silence or clipping. Output-stall
warnings require FFmpeg's media timestamp to advance, not merely a running
process or repeated progress messages. A warning reports a condition; it does
not automatically mute or restart the encoder.

Capabilities describe available provider commands and health queries. Lifecycle
steps and the always-available local `stop` command are not provider capabilities.
Status and failure diagnostics
do not include stream keys, passwords, passphrases, access tokens, or complete
publish URLs.

Twitch supports `update_stream_info`, `chat`, `announce`, `clip`, and `marker`
when the relevant credentials and token scopes are present. Required scopes are
`channel:manage:broadcast` for stream information and markers,
`user:write:chat` for chat, `moderator:manage:announcements` for announcements,
and `clips:edit` for clips. Kick supports `update_stream_info` and `chat` with
OAuth credentials. Its categories are numeric IDs.
YouTube supports `update_stream_info` with OAuth credentials.

## Overlays and participant images

### Image transform descriptions

Photos, including images added during a broadcast, slowly zoom and pan by
default. Custom `image_transforms` control the motion of photos when set.
Title cards, slates and closing credit pages keep fixed framing.

`image_transforms` is an ordered list of `ImageTransform` descriptions, empty by
default. Each entry requires a nonnegative `duration` in seconds and has optional
`offset`, `zoom`, `opacity`, and `rotation` fields, all defaulting to `None`.
Each photo plays this sequence from the beginning. Each entry's duration is the
time taken to reach that transform from the preceding entry, interpolating offset,
zoom, opacity, and rotation linearly at the overlay frame rate. The first entry
defines the starting appearance and holds it for its duration; use `0` to start
moving immediately. Zero-duration entries apply instantly.

The sequence replaces `image_duration`, `image_fade`, and `image_fade_out` when
the list is nonempty. Its total duration must be positive and shorter than
`image_interval`. After the sequence ends, the photo is hidden until the next
interval. Pause and slate freeze the sequence; skip hides the current photo for
the remainder of its interval.

`offset` is an `(x, y)` pixel offset from the center of the rendered page to the
center of the image. Positive values move right and down. Omitted offsets resolve
to `(0, 0)`. Zoom resolves to `1` when omitted and has no upper limit, allowing
photos larger than the screen to be cropped at its edges. Rotation resolves to
`0` and uses clockwise radians, matching
[FFmpeg's rotate filter](https://ffmpeg.org/ffmpeg-filters.html#rotate).
Rotation interpolates the specified numeric angles directly; a full turn can be
expressed as a change of `2 * pi` radians. Rendering samples the original decoded
photo onto the output canvas, preserving source detail when zooming without
allocating an enlarged off-screen image.

When opacity is omitted, the first and last entries resolve to `0`; interior
entries resolve to `default_opacity`, which defaults to `0.6` and must be between
`0` and `1`. A single entry is both first and last, so its default opacity is `0`.
Explicit values, including zero opacity, are preserved. Resolving defaults leaves
the configured entries unchanged.

```toml
default_opacity = 0.6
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

### Current live rendering

Live overlays are enabled by default for video streams. Set `live_overlays = false`
before starting to omit their RGBA pipe, disable all overlay display and skip
remote image-feed polling. Changing this switch requires restarting streamO;
there is no runtime command to enable it. Audio-only streams have no overlay pipe.
Disabled overlays do not require the configured title file to exist.

The compositor sends a full output-resolution RGBA frame at `overlay_frame_rate`,
even when transparent. At 1920×1080 and 10 fps that is approximately 83 MB/s
through the local pipe, plus rendering/copying/compositing work, not extra network
upload bandwidth. Target-machine performance has not been measured. Title and
title assets retain their centered `overlay_resolution` working size. Participant
photos initially fit 90% of the broadcast width and height, preserving their
proportions and enlarging smaller images. With no transform list, photos remain
centered and fade to `default_opacity` (60% by default): a 12-second fade in,
four-second hold, and four-second fade out. `image_duration` includes both fades;
the remaining time is the hold. Set `image_interval` above 20 seconds when using
these defaults. Explicit transform opacities can reach 100%.

The `title` RPC requires `visibility`: `auto`, `show`, or `hide`. Optional `text`
replaces the configured image with plain text (maximum 500 characters, wrapped
to fit). `show` holds the title; `hide` hides it; `auto` restores the automatic
schedule. Invalid or oversized replacement text leaves the previous title intact.

The `slate` RPC requires Boolean `visible` and accepts optional replacement
`text`. Its initial text is “Intermission.” A visible slate covers the entire
video with an opaque background and pauses photo rotation and automatic title
timing. Hiding it resumes them. Neither RPC changes audio mute.

Status includes `overlays.enabled`, `overlays.requested`, and `overlays.applied`.
Requested state contains a revision, title visibility/text, slate visibility/text.
Applied state is null until a complete frame has been written to the current
encoder pipe, then identifies the applied revision and cue state. This does not
prove viewer delivery. Recovery retains requested cues and reapplies them to the
new encoder. Audio-only streams and disabled overlays reject both visual RPCs.

Set `title_card` for a video stream to show a title image at startup and every
`title_interval` seconds. A title card requires a positive interval and
duration; its duration must be shorter than its interval, and both fades must
fit within its duration.

Set `image_interval` to a positive value to enable participant images. streamO
rescans each `image_dir` entry as it selects the next interval. It reserves one upcoming
photo so the controller can report that choice. After the reserved choice,
images added since startup take priority and appear once before older images
repeat. Afterwards,
`current_session_image_weight = 3` means three current-session images for each
older image. Set it to `0` to show older images whenever no new image remains.
Invalid files are logged and skipped; deleted paths leave the cycle.

Set `image_approval_required = true` before startup to require approval of
images received from the internet. Every configured `image_dir` is trusted and
never needs moderation. Keep `live_overlays = true` and a positive
`image_interval` to display approved images. Automatic acceptance remains the
default, but explicitly rejected images stay excluded even with approval disabled.

The controller uses these RPCs (operator UI remains in showCo):

| Command | Parameters | Result |
| --- | --- | --- |
| `image_queue` | Optional `after` image ID and `limit` (default 50, maximum 100) | `approval_required`, `images` with `id` and `state`, and `next_after` |
| `image_preview` | Incoming image `id` | `id` and a `data_url` containing a 320×180 PNG thumbnail |
| `image_review` | Incoming image `id` and `decision`: `approved` or `rejected` | Saved `id` and `state` |

The queue lists incoming images in filename order with states `pending`, `approved`,
or `rejected`. Pass `next_after` as `after` for the next page; null means the end.
Refresh from the beginning to discover new filenames earlier in the order.
Approvals enter the normal rotation at a subsequent image interval. Rejection
suppresses a cached photo starting with the next generated frame; already buffered
frames cannot be withdrawn from the encoder or destination. Files are retained.

Internet uploads and feed images go into `incoming/` under the first trusted
directory. That subdirectory must not also be configured as a trusted `image_dir`.
Decisions are saved atomically there at `.streamo-image-approval.json` and
survive restarts. A failed save returns an error without applying the decision;
an unreadable or malformed saved file prevents startup rather than bypassing
moderation. Incoming IDs use `incoming/filename`; trusted IDs use
`trusted/N/filename`, where N is the configured directory's one-based position.
Two directories can therefore contain the same filename without sharing an ID
or decision. Renaming an incoming file creates a new identity, and replacing
one at the same name inherits its previous decision. Use one streamO session
per incoming folder. The remote-feed cursor lives in that folder, so rejecting a
downloaded image does not download it again. These RPCs require live overlays.

Image playback controls also require a positive `image_interval`:

| Command | Parameters | Effect |
| --- | --- | --- |
| `image_skip` | None | Hide the current photo for the rest of its interval without changing approval |
| `image_pause` | Boolean `paused` | Hold or resume the photo and its timing, including fades and gaps |
| `image_next` | Trusted or approved incoming image `id` | Replace the reserved choice for the next interval |

Skipping while paused leaves the photo hidden until rotation resumes and reaches
the next interval. Choosing a photo does not interrupt the current interval or
resume a paused rotation. Malformed IDs return an error immediately. File checks
and decoding happen on the frame worker. A missing, unreadable, or unapproved
image is not reserved; status then reports the reason in
`overlays.images.error`. Deleted or subsequently rejected choices are skipped
when the interval begins. A skipped photo remains eligible for later selection.

Status reports `overlays.images.paused` and `overlays.images.next_id` (null when
there is no eligible reservation). A newly requested ID may appear until the
next frame checks it. `overlays.applied.image_id` identifies the
photo in the last complete frame written to the encoder, or null during a gap,
slate, or skipped appearance. `overlays.applied` itself is null while no frame
has reached the current encoder. These values describe local output, not viewer
delivery. Playback controls preserve state across encoder recovery but reset on
a streamO restart. The slate additionally freezes photo timing; hiding it respects
the operator's pause setting. No image command changes audio mute.



`image_dir` is a repeating trusted-source setting. In TOML, list its values in
one array in selection order. streamO gives these directories descending
default weights: four
directories receive weights `4,3,2,1`. Set `image_dir_weights` to a
comma-separated or integer list when another balance suits the show. streamO
chooses a directory for every image, including new images, according to these
relative weights, then chooses an image from that directory. Empty directories
are skipped. When there are fewer weights than directories, the final weight
applies to every remaining trusted directory. The incoming inbox has weight 1.

```toml
image_dir = ["images/live", "images/archive", "images/favourites"]
image_dir_weights = "6,2,1"
```

The equivalent integer-list form is `image_dir_weights = [6, 2, 1]`.

An optional feed downloads uploaded images into the incoming inbox. Operator
uploads use the same inbox. All configured directories are trusted image sources.

```toml
image_dir = ["images"]
image_interval = 30.0
image_duration = 20.0
image_fade = 12.0
image_fade_out = 4.0

[image_feed]
url = "https://example.com/foto.php"
token = "replace-with-the-room-token"
poll_interval = 2.0
```

### Deploying the upload page

The upload application in `web/foto.php` lets participants submit
photos without joining the showCo network. Their browser prepares each photo as
a JPEG no larger than 2048 pixels on either side, then sends it to `ax.to`.
streamO polls the server over outbound HTTPS and stores each new JPEG in
the incoming inbox.

The page uses French when the browser's primary language begins with `fr` and
English for every other browser. Browsers that support HEIC can prepare those
photos without a server-side converter. There is no WebAssembly fallback. If a
browser cannot decode a selected HEIC photo, the page explains that limitation
and asks the participant to contact Tom.

On the Virtualmin server, copy the PHP file into the virtual server's document
root, create a private data directory writable by its PHP-FPM user, and expose
these two environment variables to that PHP-FPM pool:

```text
STREAMO_IMAGE_TOKEN=<a new random secret of at least 20 characters>
STREAMO_IMAGE_DATA_DIR=/home/example/streamo-image-data
```

The data directory must remain outside the document root. The PHP installation
needs the normally enabled `fileinfo` extension and must allow uploads of at
least 8 MiB. The application accepts only JPEG files whose dimensions and size
fit the same limits enforced by the browser.

From the repository, run
`scripts/copy-server.sh --dry-run USER@HOST:DESTINATION` to inspect the upload,
then omit `--dry-run` to copy it.
The target is required and displayed before transfer. On the server, run
`scripts/set-secret.sh` as root to enter the room token at a private prompt,
or use `scripts/set-secret.sh --token-file PRIVATE_FILE` with a file readable
only by its owner.

If the PHP file is available at `https://ax.to/show/foto.php`, put this URL in
streamO's TOML configuration using the same token:

```toml
image_dir = ["images"]
current_session_image_weight = 3
image_interval = 30.0
image_duration = 20.0
image_fade = 12.0
image_fade_out = 4.0

[image_feed]
url = "https://ax.to/show/foto.php"
token = "replace-with-the-room-token"
poll_interval = 2.0
```

The participant URL, suitable for a room-only QR code, is:

```text
https://ax.to/show/foto.php?token=replace-with-the-room-token
```

Treat the URL as a capability: anyone who receives it can submit images. streamO
keeps a per-feed cursor inside the incoming inbox, so restarting streamO or removing a
local image does not download it again. After the show, remove the uploaded JPEGs
and `images.jsonl` from `STREAMO_IMAGE_DATA_DIR`. Use an empty data directory and
a new token for the next show.

The server returns at most 1000 entries per poll. streamO logs and skips entries
whose images are missing (HTTP 404/410), too large, or invalid. Transient download
failures retain the cursor for retry. The cursor persists across restarts.

## YouTube and Kick authorization

For YouTube, enable the YouTube Data API, create a Desktop OAuth client, and
download its client-secrets JSON file. Authorize on a machine with a browser:

```bash
uv run streamo auth youtube --client-secrets client-secret.json
```

streamO stores reusable credentials in `~/.config/streamo/youtube-auth.toml`
with restrictive permissions. It requests the `youtube.force-ssl` scope. A
Google consent screen in Testing can issue refresh tokens that expire after
seven days; use Production for a persistent installation.

For Kick, create an application, register `http://127.0.0.1:8765/` as its
redirect URL, and create a private TOML file containing `client_id` and
`client_secret`. Then run:

```bash
uv run streamo auth kick --client-secrets kick-client.toml
```

streamO stores reusable credentials in `~/.config/streamo/kick-auth.toml` and
rotates Kick refresh tokens. It requests `channel:read`, `channel:write`,
`chat:write`, and `streamkey:read`.

For either provider on a machine without a browser, tunnel the callback port
from a machine with one, then use `--no-browser` and `--callback-port 8765`:

```bash
ssh -L 8765:127.0.0.1:8765 target
```

Open the authorization URL printed by streamO in the local browser. The
provider's redirect URL and the configured callback port must match.

For OAuth, keep the encoding sections from the initial example and replace the
provider section with one of these:

```toml
[streaming_service]
service = "youtube"
credentials = "~/.config/streamo/youtube-auth.toml"
stream_id = "replace-with-live-stream-id"
broadcast_id = "replace-with-live-broadcast-id"
auto_start = true
auto_stop = true

[streaming_service.metadata]
title = "Live show"
category = "10"
privacy = "unlisted"
```

```toml
[streaming_service]
service = "kick"
credentials = "~/.config/streamo/kick-auth.toml"
channel = "replace-with-channel-slug"

[streaming_service.metadata]
title = "Live show"
category = "15"
tags = ["music", "live"]
```

An optional `scheduled_start` is a TOML datetime with a timezone. YouTube also
accepts `description`, `tags`, and `privacy` (`public`, `unlisted`, or `private`).
Kick chat accepts a `message` string; updates accept `title`, `category` or
`category_id`, and `tags`. Provider operations require their corresponding scopes.

## Preparing visual media

The scripts use FFmpeg, FFprobe, and, where noted, FFplay.

Preview a video's loop point interactively:

```bash
uv run python -m scripts.preview_loops videos/*.mp4
```

Enter `r` to replay, `l` to create and accept a forward/backward loop, `m` to
mark the original as already looping, or return to leave the file in place.
Accepted loops go to `loops/`; source files used to create a loop go to
`originals/`. Files whose names contain `looped` are moved to `loops/`
unchanged.

Automatically convert files whose first and near-final frames differ by at
least the configured threshold:

```bash
uv run python -m scripts.auto_loop videos/*.mp4
```

Files that might already loop remain in place. Converted loops go to `loops/`
and their source files go to `originals/`.

Build a visual bed from looped videos and still images:

```bash
uv run python -m scripts.render \
  --inputs a-looped.mp4 b-looped.mp4 still.png \
  --output visual-bed.mp4 \
  --duration 1h \
  --seed 1234 \
  --title-card title.md
```

The renderer starts from black, selects randomly from all media except the immediate predecessor, crossfades
between scenes, and can overlay a PNG, other supported still image, or rendered
Markdown title card. Still-image scenes gradually zoom and pan over their
duration. The exported MP4 includes the photo motion, with fixed framing for the
opening and recurring title cards.

The complete composition fades to black over the final `--title-fade` seconds
(default four), including any title overlay. The last frame is black so playback
can loop back to the opening black without a cut to a lit image. The fade stays
within the requested movie duration and applies at the end of the whole movie,
including when rendering in segments. Setting `--title-fade 0` disables it.
Existing movies need to be rendered again to include the final fade.

Add `--plan` (or `-p`) to print the generated render plan as TOML before
rendering. Add `--plan-only` (or `-P`) to print it without rendering:

```bash
uv run python -m scripts.render \
  --inputs a-looped.mp4 b-looped.mp4 \
  --output visual-bed.mp4 \
  --plan-only > visual-bed.toml
```

Run a saved plan without rebuilding its randomized scene selection:

```bash
uv run python -m scripts.render --inputs visual-bed.toml
```

A plan includes its render settings and is the sole input. `--plan` and
`--plan-only` are only for creating plans, so they cannot be used when running
one.

The automatic loop check is a heuristic: it compares the first frame with a
sample 0.25 seconds before the end, not the exact loop boundary. It does not
prove that a source loops seamlessly. Random scene selection prevents immediate
repeats when distinct inputs are available; it does not guarantee each source
appears once per cycle.

To create a forward/backward loop without moving the original, use
`uv run python -m scripts.loop_videos videos/*.mp4`. To prepare smaller 720p
H.264 sources, use `uv run python -m scripts.reencode_videos output/ videos/*.mp4`.
Its default bitrate is capped at 1200 kbps and 80% of the source bitrate;
`--max-bitrate-kbps` accepts values such as `1.5Mbps`, and `--source-ratio`
adjusts the proportional limit. The renderer's time, frame-rate, and dimension
options likewise accept units, and hand-written saved plans accept unit-bearing
durations.

Media outputs are published only after a successful render. Existing outputs,
archive collisions, and duplicate re-encoding stems are rejected. Choose a new
output path if the target already exists. New render plans contain absolute
paths; relative paths in hand-written plans resolve from the plan’s directory.
Saved plans reject empty/short timelines, invalid durations, missing transitions,
and excessive overlaps before rendering. Filter graphs are passed through a file
to avoid oversized command arguments. Long renders are composed from bounded
segments and concatenated after each segment succeeds. Segment joins preserve
the output frame count, though transition and title fades can differ around a
join.

## Development

The public help is recorded with reccy’s `cli_help` pytest fixture.
Behavior tests separately cover lifecycle, routing, recovery, and media handling.

Run the test suite with:

```bash
uv run pytest
```

Source responsibilities are separated into `provider_config.py` (configuration),
`providers.py` (adapters and ingest output), `composition.py` (live FFmpeg graph),
`streamer.py` (process lifecycle), and `audio.py` (capture). Offline media uses
`scripts/render_plan.py` for planning, `scripts/title_card.py` for Markdown cards,
and `scripts/render.py` for execution. See [the feature plan](https://github.com/rec/streamo/blob/main/plan/features.md)
for remaining proposals and [the handover](handover.md) for decisions and
verification limits.

### Visual-bed lifetime

FFmpeg reads the configured movie directly, including on encoder retries.
Keep that file available and unchanged throughout the stream. Audience photo
ingestion remains a separate live workflow.
