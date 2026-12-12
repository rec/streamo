# Add titles and animate photos

On macOS or Linux, place photos in `images/` beside your config. Add
these settings above the first TOML table. Omit the title line if you
only want photos.

```toml
title_card = "title.png"
image_interval = 30
```

The title appears at startup and every three minutes for eight seconds.
A photo appears every 30 seconds, pans and zooms for 20 seconds including
fades, and reaches 60% opacity. Set `default_opacity = 1` for full opacity.

## Customize the movement

Append these three positions to fade in while zooming to twice the size
and moving 100 pixels right, then fade out in place. The screen crops
anything outside the frame.

```toml
[[image_transforms]]
duration = 0

[[image_transforms]]
duration = 12
zoom = 2
offset = [100, 0]

[[image_transforms]]
duration = 4
zoom = 2
offset = [100, 0]
```

The first duration holds the starting pose. Each later duration gives
the seconds to reach that pose. Keep their sum below `image_interval`.
These durations replace the usual photo and fade timings.

Offsets measure pixels right and down from center. Rotation is clockwise
in radians. Omitted opacity is zero at both ends and `default_opacity`
in between. Use at least one middle pose for a visible fade.
