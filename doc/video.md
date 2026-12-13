# Make a looping background video

From the checkout, combine clips and stills into a one-hour movie with
crossfades. These dimensions and frame rate match the default Twitch output.
Choose an unused output filename.

```bash
python -m streamo.media_tools.render --inputs river.mp4 sky.png \
  --output visual-bed.mp4 --width 1280 --height 720 --fps 30
```

Put the movie beside your config and set `video = "visual-bed.mp4"` at
the top. For a shorter movie, add `--duration 5m` to the render command.

To save the scene order before rendering, append
`--plan-only > show.toml` to the first command. Keep the plan beside
any files it names with relative paths. Render it with

```bash
python -m streamo.media_tools.render --inputs show.toml
```

To check loop points first, run `python -m streamo.media_tools.preview_loops river.mp4`.
Accepting a loop can move the source to `originals/` and the loop to
`loops/`. Use the new path when rendering. Keep reversed clips short.
A minute of 1080p video at 30 fps can require over 5 GiB of memory.
