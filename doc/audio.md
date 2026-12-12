# Take audio from recs

Start recs with `--forward-audio`. Remove `device_name`, `channel` and
`sample_rate` from the top of your streamO config. Add this table using
the source name reported by recs and the physical left and right channels,
numbered from 1.

```toml
[recs_input]
daemon = true
source = "X18"
channels = [17, 18]
```

Only one subscriber can use a source. To follow a specific standalone
recs process, replace `daemon = true` with its process ID, for example
`instance = 1234`. Only daemon mode can reconnect to a replacement process.

Allow up to 30 seconds for fresh audio at startup. Silence counts if recs
is capturing. A pause or mute keeps the stream running silently. If the
feed drops unexpectedly, streamO sends silence for up to 30 seconds
while reconnecting, then ends the broadcast if audio is still unavailable.
