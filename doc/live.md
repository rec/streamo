# Run a broadcast

After [previewing](start.md), publish from the foreground with the command
below. Press Ctrl+C to stop. Keep the movie in place throughout the show.

```bash
streamo
```

On a showCo-managed Pi, start and stop from showCo. Install the Linux service
with `streamo daemon install --manual` for this setup. It requires showCo
authorization and fresh audio from the [recs daemon](audio.md).

**A standalone service can go live on installation or boot.** Use
`streamo daemon install` only if you want this. Check it with
`streamo daemon status` and stop it with `streamo daemon stop`.

## Confirm delivery

Open the destination channel and check picture and sound. On Twitch,
`publishing` means output has started but the channel is unverified.
`streaming` or `muted` means Twitch recently confirmed the channel was
live. Another encoder can make that same channel appear live. A key alone
cannot [confirm status](destinations.md). Disable `bandwidth_test` for a public show.

Video uses the local display by default. On Linux, check access to
`/dev/dri` if HDMI fails. Set `local_display = false` to publish without it.

## If output stops

Check showCo for startup errors, audio loss and retries. For a standalone
stream, set `recover_publish = true` before startup to retry encoder failures
and stalls. Check the first failure in the service log.

- Linux `~/.local/state/streamo/streamo.log`
- macOS `~/Library/Logs/streamo/streamo.log`
- Windows `%LOCALAPPDATA%/streamo/logs/streamo.log`
