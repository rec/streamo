# streamO issues

Static review of `c9cea65` on 2026-12-12. Cross-project observations use the
local showCo checkout at `06867c8`. No live broadcast, hardware test or fault
injection was performed. The checks below describe how to verify fixes.

## Address before the next show

1. **A previous show's credits can hang the next shutdown.**
   `ClosingSequence._load` restores `completed`. After *any* return from
   `streamer.stream`, `Streamo.run` in `config.py` then waits for a stop command.
   A normal stop already consumed that command. Even a failed startup can
   wait indefinitely and delay managed recovery. A restored `failed` also
   suppresses standalone retries in `streamer.stream`. Keep historical status
   for showCo, but only act on a closing operation started in this run.
   Check a second run after both outcomes, including preview and encoder failure.

2. **Approval follows the filename across uploads.** Approve `incoming/a.jpg`,
   remove it with `remove_last_image`, then upload a different `a.jpg`.
   `control.unique_image_path` reuses the name and `ImageApproval.allows`
   accepts the old decision, even after restart. A pending review can also
   race replacement. Identify the actual revision shown in the preview and
   require that revision at review and playback. Test rejection as well.

3. **An old Twitch result can confirm a new encoder.** `streamer.stream`
   starts one `HealthPoller` for the whole retry loop. A query begun before
   failure or during backoff can return after `begin_encoder_attempt` clears
   health. `set_remote_health` dates the result on receipt. First progress
   can then show `streaming` on stale evidence. Discard results from earlier
   attempts and poll promptly after output starts. Test with a delayed live
   reply followed by an offline reply. Helix confirms the configured channel,
   which alone cannot identify the encoder feeding it.

4. **An established socket can mask stalled output indefinitely.**
   `TwitchTransport.failure` keeps extending its deadline while a TCP socket
   on the port is established. `RuntimeState.evaluate_warnings` raises
   `output_stalled` but leaves the stream state alone. With FFmpeg still
   running, the retry loop never starts. Surface the stall to showCo and
   define when to end a stuck attempt. Test both a connection with no first
   progress and a freeze mid-show. Keep the warning threshold distinct from
   the startup deadline.

5. **showCo can miss lost audio and report an invalid state on retry.**
   `RecsAudio.update` generates silence during outages. `AudioOutput.write_audio`
   updates `last_audio_at` even for this silence and before a successful write.
   showCo's `streamo/client.py` checks this timestamp, ignores `audio_error`
   and `warnings`, and excludes `recovering` from accepted states. Expose
   capture freshness separately, honor intentional pauses, and check the
   client against real status payloads for disconnection, stalls and backoff.

6. **Direct capture cannot keep up at 192 kHz.** `AudioCapture` queues
   1,024-frame blocks. `run_attempt` consumes at most one per iteration and
   sleeps 10 ms. Even with instant writes the ceiling is 102,400 frames/s.
   At 192 kHz the queue must overflow. Drain ready blocks within a bounded
   time budget and check sustained capture with partial writes and stop requests.

7. **HDMI disconnection can interrupt broadcast audio.**
   `LocalDisplayController.stop_player` waits up to five seconds before
   killing FFplay on the same thread that feeds FFmpeg, checks permission
   and handles stop. recs retains only 100 ms and direct capture about a
   second. Reap the player without blocking that loop. Test a player that
   ignores termination while audio continues.

## Recovery, errors and data integrity

8. **A broken overlay pipe can defeat encoder recovery.**
   `run_attempt` checks FFmpeg and the overlay thread separately. If the
   writer sees a broken pipe between those checks, the worker check can
   raise `OverlayWorkerError`, bypassing stderr classification and retries.
   Distinguish pipe closure during encoder exit from a rendering exception.
   Exercise both orders of process exit and writer termination.

9. **Some failures disappear from the service log.** In `streamer.py` the
   Linux transport timeout and disconnect paths skip the independent internet
   checks in `network.py`. On standalone recovery, `publish_failed` and
   `record_output_progress` only add in-memory incidents. `Streamo.run` saves
   an error only on final nonzero return. Log the classified failure and
   recovery once per transition, including launch errors without FFmpeg stderr.
   Check the log after a successful retry.

10. **Shutdown can wait forever on a remote request.** `HealthPoller.close`
    and `ImageFeedPoller.stop` join without a deadline. Socket timeouts do
    not bound the total duration of a trickling response. The provider
    transports also read whole bodies without size limits. Bound response
    sizes and total work, including shutdown. Handle truncated HTTP bodies
    such as `IncompleteRead` so they cannot silently kill either polling loop.

11. **Preflight and startup disagree.** `preflight.check_recs_audio` misses
    `rpc.RemoteError` (a RuntimeError in the locked reccy), so an RPC refusal
    can replace the JSON report with a traceback. `check_media` skips credit
    pages that can fail at startup. Conversely, with scaling enabled,
    `Streamo.validate_media` merely opens the movie, so `daemon validate` can
    accept a text file. Share media checks, keep cadence optional, and test
    a missing credit graphic, a nonmovie and a refused recs command.

12. **Failures before the control server starts can bypass saved errors.**
    `Streamo.run` validates media, creates the provider and loads closing
    state before starting reccy. Missing OAuth files, malformed closing JSON
    and unreadable graphics can escape the narrow `VideoProbeError` handler
    in `daemon.run`. Report a concise, credential-safe startup reason and
    verify what showCo sees when no RPC socket ever appears.

13. **Closing completion measures wall time only.** `ClosingSequence.tick`
    can skip pages on a clock jump, wait too long after a backward adjustment,
    or report completion while the overlay pipe is stalled. `stream` checks
    the clock again after teardown, so an early stop can become a successful
    close during cleanup. Use monotonic elapsed time, retain wall timestamps
    for display, and distinguish finishing the sequence from an external stop.
    Test a blocked final frame and a stop just before the deadline.

14. **Batch rollback can delete another upload.** `control.store_images`
    releases the publication lock after a failed rename and reacquires it
    for rollback. Another request can remove and reuse a published name in
    between. The feed writes outside that lock and the scheduler can observe
    partial batches. Keep rollback under the same lock, coordinate inbox
    writers and verify ownership before deletion. Test failure on file two.

15. **A damaged upload manifest can lose photos.** In `web/foto.php`,
    interruption between moving a JPEG and appending its ID leaves an orphan.
    A partial final JSON line can also swallow the next append. The tail scan
    ignores malformed records and may reuse an occupied ID. Under the existing
    lock, check the last complete record and destination before writing.
    Test an orphan JPEG and an unterminated record across restart.

16. **Loop tools can overwrite or strand originals.** `preview_loops.py`
    and `auto_loop.py` check existence before `shutil.move`. A competing
    destination can appear meanwhile. A cross-filesystem preview move can
    leave a partial output, and a failed archive move leaves a completed loop
    blocking the next attempt. Use the no-overwrite publication pattern in
    `media_output.py` and make interrupted moves recoverable.

17. **YouTube changes the broadcast before validating the destination.**
    `YouTubeApi.prepare` updates and binds before `youtube_ingest` parses the
    response and `YouTubeServiceAdapter.prepare` validates the resulting
    encoding. An incompatible HLS profile can therefore alter a scheduled
    show and then fail locally. The RTMPS lookup also evaluates the fallback
    `ingestionAddress` eagerly, rejecting a response with only the preferred
    address. Validate first. Check that invalid ingest data causes no PUT
    or bind and that either RTMP address works independently.

18. **Windows video overlays cannot use the current pipe setup.**
    `run_attempt` passes a nonempty POSIX `pass_fds` to `Popen` when overlays
    are enabled by default. Windows rejects this. Flag it in preflight and
    document disabling overlays until a supported transport is available.

## Memory, throughput and maintenance

19. **Photo rendering makes several full-screen copies per frame.**
    `ImageFrameProducer.frame` converts Pillow output through NumPy and bytes,
    then `LiveOverlays.frame` rebuilds a Pillow image. At 3840 × 2160 one RGBA
    buffer is about 32 MiB. Keep Pillow images through composition, adjust
    alpha with a lookup table and serialize once. Skip transparent frames'
    photo conversion. Compare peak memory and frame times on the Pi.

20. **Long loop conversions can exhaust memory.** `loop_videos.ffmpeg_command`
    reverses the entire decoded movie before trimming. One minute of 1080p30
    8-bit 4:2:0 frames alone is about 5.2 GiB. Reverse bounded sections in
    reverse order or warn before large jobs. Check frame order at joins.

21. **Photo scheduling repeatedly scans and sorts the same paths.**
    `ImageScheduler.next_image` rebuilds sets and filters every pending list.
    `next_from` scans paths per directory and removes the first list element.
    Failed decodes repeat the scan and can draw the same bad path twice,
    ending a slot while usable photos remain. Group candidates once per
    selection, exclude failed paths for that slot and pop shuffled lists
    from the end. Preserve weighting and first-show priority.

22. **The stop queue has only one message.** `ControlCommand.payload` is never
    read. Repeated stops accumulate and a stop can be consumed before a later
    wait. A session-scoped `threading.Event` would express cancellation directly.
    Keep the post-credits acknowledgement behavior covered by issue 1.

23. **Provider abstractions obscure what actually runs.** In `providers.py`
    four empty adapters behave like `GenericServiceAdapter`, all `publish`
    and `finish` hooks are no-ops, and playback never reads
    `PreparedStream.remote_ids`. Check external callers before pruning.
    In `streamer.py`, `published` means the health poller started. Rename it
    accordingly. Separate session/retry decisions from process supervision
    when fixing the exit races.

24. **Consolidate repeated helpers.** The same FFprobe duration check appears
    in `render.py`, `preview_loops.py` and `reencode_videos.py`. The two loop
    tools also duplicate name and output rules. Share these in the existing
    media modules. `credentials.write_private_toml` can use reccy's
    `runtime.files.atomic_output` with explicit private permissions before
    publication. Keep the no-overwrite media helper separate because reccy
    replaces existing files.

## Operator documentation

25. **Correct the showCo instructions in `doc/streamo.md`.** The local
    showCo client and UI have no callers for the photo review, pause, skip
    or next RPCs. Verify the deployed version before promising those controls.
    With approval required, operators need a working way to release photos.
    Also qualify the logging and connectivity claims in issue 9.

26. **Make the examples work together.** The render example defaults to
    640 × 360 at 24 fps. Both video examples expect 1280 × 720 at 30 fps
    with scaling off. Add `--width 1280 --height 720 --fps 30`. Explain that
    `--plan-only` produces reusable TOML while `--plan` also prints the
    schedule or progress to stdout. In the Twitch example, tell key-only
    users to omit the three API placeholders or metadata setup will try
    to authenticate with them.

27. **Label the upload scripts as host-specific.** `copy-server.sh` forces
    ownership to `ax:ax`. `set-secret.sh` selects that user's PHP-FPM pool
    and fixes the data directory under `/home/ax`. The guide presents both
    as general deployment commands. State these assumptions before the
    commands and explain that rotating the token alone reuses old server
    photos with a fresh local cursor.

## Additional work beyond the prompt

None.
