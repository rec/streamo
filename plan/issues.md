# streamO audit resolution

The original findings and suggested checks are in commit `4ac3d3a`.
The numbers below match that review. The [operator guide](../doc/streamo.md)
covers the settings and limitations.

## Live operation

1. Only a closing operation completed in this session waits for acknowledgement.
   A previous failure no longer suppresses encoder retries.
2. Approval and rejection follow the SHA-256 digest of the previewed photo
   and its name. Playback checks the decoded source against the decision.
3. Health polling starts after first progress on each encoder attempt.
   Replies from previous attempts are discarded.
4. An established socket cannot keep an encoder alive indefinitely without
   progress. Startup uses the managed deadline or 45 seconds. A later stall
   ends the attempt after 30 seconds.
5. Generated silence no longer advances capture statistics. showCo commit
   `fc2639c` handles retries, stalls, missing audio and intentional pauses.
6. Direct capture drains multiple blocks and partial writes per control tick
   with a fixed work limit. The regression covers 192 kHz.
7. HDMI disconnect signals the retiring player and polls it on later ticks.
8. A broken overlay pipe allows one second for FFmpeg's exit diagnostics.
   An independently failed renderer still stops the attempt immediately.
9. Transport failures run connectivity checks. Failure and recovery transitions
   are logged even if a later attempt succeeds.
10. Provider and feed body reads have size and elapsed-time limits.
    Shutdown waits at most one second per polling thread. An in-flight
    network call can outlive that wait.
11. Preflight handles recs refusals and shares movie and graphics checks
    with startup. Scaling still requires a video stream.
12. Publishing saves startup errors for media, credentials and closing state
    through reccy even before the RPC socket opens.
13. Credits use monotonic elapsed time. Completion requires black to reach
    the encoder pipe, followed by encoder cleanup. A stop remains a stop.

## Files and media

14. Inbox writers and scans share a publication lock. Batch rollback checks
    file identity before removing its own links.
15. PHP refuses to append after a damaged final record or reuse an orphan
    JPEG's ID. Recovery preserves the interrupted upload for inspection.
16. Loop tools stage beside the source, publish without replacement and
    preserve the source on archive collisions.
17. YouTube validates the destination before updating or binding a broadcast.
    The secure address works without a fallback address.
18. Windows preflight and startup explain how to disable unsupported overlays.
19. Photo composition stays in Pillow until final serialization and skips
    transparent photos.
20. Loop tools warn before reversing 300 or more frames. FFmpeg still buffers
    the decoded movie, so memory use grows with clip length.
21. The scheduler groups paths by directory, pops from shuffled lists and
    retries bad decodes from the remaining candidates without rescanning.
22. A session event replaces the consumable stop queue.
23. Provider preparation returns FFmpeg output directly. Removed unused
    lifecycle hooks, remote ID copies and empty adapters.
24. Media tools share duration probing and loop naming. Credential writes
    use reccy's atomic output with private permissions.

## Operator guide

25. The guide shows local review with the preview revision and describes
    which errors showCo reports.
26. Render dimensions and frame rate match the video examples. The guide
    explains plan redirection and key-only Twitch setup.
27. Upload instructions identify the host account, PHP pool, storage
    directory and consequences of rotating only the token.

## Verification boundaries

Unit tests exercise the failure paths with local files, simulated clocks,
mocked processes and provider replies. They do not measure Pi memory or
timing, test physical hotplug, or confirm public delivery.

## Additional work beyond the prompt

None.
