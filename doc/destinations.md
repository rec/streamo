# Choose a destination

Use the [minimal Twitch setup](start.md) for a stream key alone. For
another destination, copy a complete configuration and replace its
example paths and credentials.

- [Twitch with channel status and metadata](https://github.com/rec/streamo/blob/main/examples/twitch.toml)
- [Custom RTMPS server](https://github.com/rec/streamo/blob/main/examples/generic-rtmps.toml)
- [Audio-only Icecast](https://github.com/rec/streamo/blob/main/examples/icecast.toml)

For Twitch live confirmation, supply all three values in
`[streaming_service]` for the channel you intend to use. Remove these
lines if you have only a stream key. Placeholder values can prevent startup.

```toml
client_id = "your-client-id"
access_token = "your-access-token"
broadcaster_id = "123456789"
```

## Authorize YouTube or Kick

For YouTube, enable the YouTube Data API and download Desktop OAuth client
secrets. For Kick, register `http://127.0.0.1:8765/` as the callback and
save `client_id` and `client_secret` in a private TOML file. Run the
command for your provider and complete the browser prompt.

```bash
streamo auth youtube --client-secrets client-secret.json
streamo auth kick --client-secrets kick-client.toml
```

In `[streaming_service]`, set `credentials` to `"youtube-auth.toml"` or
`"kick-auth.toml"` if your config is in `~/.config/streamo/`. Otherwise
use the full path to the generated file there. For YouTube, supply an
existing `stream_id` and `broadcast_id`. For Kick, set `channel` to the channel slug.

On a headless host, connect with `ssh -L 8765:127.0.0.1:8765 target`
and add `--no-browser --callback-port 8765` to the authorization command.
