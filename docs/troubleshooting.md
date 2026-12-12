# Troubleshooting

**English** | [日本語](ja/troubleshooting.md)

Start with `-v`; it adds connection, state and frame-count logs.

```sh
uv run calli-bridge -v probe
```

## `probe` reports `unavailable`

- check that `phone audio` is running
- check `CALLI_AUDIO_URL` (default `ws://127.0.0.1:8765/ws`)
- if `phone audio` listens on another port, pass a matching `--calli-url`
- calli's `/ws` requires the token printed by `phone audio`. Append
  `?token=<token>` to the URL, or start `phone audio --token <token>` and use
  that value
- calli assumes a `127.0.0.1` bind plus an SSH tunnel. Do not expose it directly
  on `0.0.0.0` from another machine

```sh
ss -ltnp | grep 8765
```

## Stuck at `status: waiting for an active call`

`phone audio` does not stream PCM until the call is `active`.

```sh
./target/release/phone status
./target/release/phone dial +819012345678 --yes
# or answer an incoming call with phone answer
```

`phone watch` shows the state.

## `busy: another audio client is already connected`

`phone audio` supports one client. Close the browser tab or the other
`calli-bridge` and reconnect.

## No audio reaches the phone / the other party is inaudible

The 5-second log line shows where it stops:

```text
calli=in call (audio bridge connected); phone->chat 250 frames (peak -23 dBFS),
chat->phone 180 frames (peak -30 dBFS); telegram: account speaking allowed, ...
```

| Log | Meaning |
|---|---|
| `calli=busy: ...` / `this bridge receives NO phone audio` | another client (a browser tab, including one opened through VS Code port forwarding) is using `phone audio` |
| `phone->chat 0 frames` while in a call | calli is not delivering phone audio (check `phone audio`'s log) |
| `phone->chat ... (peak silent)` | phone audio is arriving but silent |
| Telegram `account NOT in the voice chat` / `muted by an admin` | the bridge account is not in the voice chat or cannot speak |
| Discord `NOT playing` / `SERVER-MUTED` / `SUPPRESSED` | the bot's playback stopped or is muted |
| Discord `DAVE v1 NOT ready` persists | E2E key exchange has not finished; Discord drops the bot's audio. Check that `davey` is not 0.2 or newer (0.1.x is required) |
| Telegram `NOT in the call (bridge connection lost)` / `The userbot is not in a call` | the bridge was removed from the voice chat. Almost always caused by joining from the Telegram app with the same account |
| many `phone->chat ... N dropped` | dropped phone audio. Check the bridge's CPU load |

Listen on Telegram with an account **separate from the bridge**. Telegram allows
one connection per account to the same voice chat, so joining from the app with
the same account kicks the bridge out.

- is the call `active`?
- does `phone audio` log `bridge started`?
- does `loopback` round-trip audio with the phone?
- are the HFP SCO nodes visible? (calli's `docs/network-audio.md`)
- is the account muted or restricted on Telegram / Discord?

## Chat commands (`/call`, ...)

### "cannot connect to phoned" (`daemon_unavailable`)

- is `phoned --backend hfp --audio` running?
- does the bridge use the same socket as the `phone` CLI? If you use
  `CALLI_SOCKET`, pass the same value to calli-bridge (or use `--calli-socket`)

### Discord slash commands do not appear

- did the invite URL include the `applications.commands` scope?
- does the log show `registered 6 slash commands`?
- reload the Discord client (Ctrl+R)

### Telegram does not react to commands

- was the message sent in the `TELEGRAM_CHAT_ID` group?
- does the command start with `/`, as in `/call`? (check the receive log with
  `-v`)

## Telegram

### `no active group call` / cannot join

- **start a voice chat** in the target group / channel, then start the bridge
- is the account in the group?
- is `TELEGRAM_CHAT_ID` correct (`-100...` or `@username`)?

### Cannot log in

- are `api_id` / `api_hash` correct?
- did you complete the confirmation code / two-step verification?
- to start over with a broken session:

```sh
rm -f calli-bridge.session calli-bridge.session-journal
```

### Audio only works in one direction

- sending: is `cannot send to Telegram (...)` logged? (the voice chat ended or
  the bridge was kicked). Audio is sent in 10 ms units, so the old
  "Cannot Add 10 ms audio" failures no longer occur
- receiving: is the `stream_frame` handler registered?
- is the account muted?

## Discord

### The bot does not join the channel

- are `DISCORD_GUILD_ID` / `DISCORD_VOICE_CHANNEL_ID` correct?
- does the bot have the `Connect` permission?
- is the bot token correct?

### Received audio is noise or silence

- this is Discord's DAVE (E2E encryption). This adapter decrypts incoming audio.
  Check the 5-second `DAVE receive: N decrypted, M dropped` line with `-v`:
  - decrypted does not grow, only dropped grows → key exchange has not finished.
    Remove the bot from the channel and restart it
  - a `Discord audio cannot be decrypted (DAVE)` warning → the reason is in the
    log
- are `discord.py>=2.7` and `davey` installed?

```sh
uv pip list | grep -Ei 'discord|davey|pynacl'
```

- sending alone is unaffected by DAVE. Check the phone → Discord direction first

## Checking the calli side end-to-end without an account

Using calli's `scripts/fake-audio` and the mock backend, you can verify the
WebSocket and the bridge without hardware or real accounts.

```sh
# in the calli repository
cd path/to/calli
export PATH="$PWD/scripts/fake-audio:$PATH"
export CALLI_SOCKET=/tmp/calli-bridge-e2e/phoned.sock
export CALLI_FAKE_PLAYBACK=/tmp/calli-bridge-e2e/playback.pcm
export CALLI_AUDIO_TOKEN=test-token
rm -rf /tmp/calli-bridge-e2e && mkdir -p /tmp/calli-bridge-e2e

./target/debug/phoned --backend mock >/tmp/calli-bridge-phoned.log 2>&1 &
./target/debug/phone audio --listen 127.0.0.1:18766 >/tmp/calli-bridge-audio.log 2>&1 &
sleep 1
./target/debug/phone dial +819012345678 --yes
sleep 1

# in calli-bridge
cd path/to/calli-bridge
uv run calli-bridge --calli-url 'ws://127.0.0.1:18766/ws?token=test-token' loopback --seconds 3

# check the written PCM (the tone is being sent)
wc -c /tmp/calli-bridge-e2e/playback.pcm
```

Expected logs:

```text
INFO calli_bridge.calli: connected to ws://127.0.0.1:18766/ws?token=test-token
INFO calli_bridge.calli: calli status: in call (audio bridge connected)
INFO calli_bridge.bridge: bridge stopped (146 frames to chat, 146 frames to phone)
```

If `playback.pcm` contains a tone in multiples of 640 bytes, the round trip
calli → this adapter → calli works.

## Tests

```sh
uv run --extra dev pytest
```

No real account or call is required. The tests check:

- 16k ↔ 48k resampling length, constant-signal preservation, removal above
  8 kHz, and continuity across frame boundaries
- mixing multiple speakers
- `/call` `/answer` `/reject` `/hangup` `/status` and notifications over the
  control socket (fake phoned)
- DAVE receive decryption hook (encrypted, plaintext, silence, missing key)
- stereo ↔ mono conversion
- 640-byte frame splitting (keeping the remainder)
- `phone audio` WebSocket state, receive, send, and reassembly of split frames
- two-way bridge transfer and silence keep-alive
