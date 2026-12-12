# calli-bridge

**English** | [日本語](README.ja.md)

A minimal **example adapter** that relays [`calli`](https://github.com/sunoi221/calli)
calli's call audio into **Telegram / Discord voice calls**.

It is separate from calli itself. It does not depend on calli's crates or
internal protocol; it only uses the WebSocket published by `calli audio`
(16 kHz mono PCM). It is also a test of whether calli's CLI / API is genuinely
reusable from other languages and separate projects.

> **Status: experimental (MVP)**
> The calli side has been verified end-to-end with simulated audio. Real
> Telegram / Discord accounts and real voice calls have not been tested in this
> development environment, because accounts cannot be provisioned here. The
> procedure and known limitations are documented in this README and in `docs/`.

## What it does

```
Telegram call (user account / MTProto)
        │  PyTgCalls
        ▼
   calli-bridge  ◀── WebSocket ──▶  calli audio  ── pw-cat ── HFP SCO
        ▲
        │  discord.py + voice-recv
Discord call (bot)
```

- the other party's voice → Telegram / Discord call participants
- Telegram / Discord participants' voice → the other party
- while the phone is idle or not in a call, send silence to the chat side every
  20 ms to keep the call open
- control the phone from chat commands (`/call`, `/answer`, `/reject`,
  `/hangup`, `/status`); incoming calls, call start and call end are announced
  in chat
- `probe` / `loopback` let you check the calli side without a chat account

Start **either** Telegram or Discord (using both at once would require two
clients on the same calli audio stream, which the current `calli audio` does not
support; it allows one client).

## Phone control from chat

`calli-bridge telegram` / `calli-bridge discord` can control the phone through
calli's control socket (the same `phoned.sock` as the `calli` CLI; see calli's
`docs/protocol.md`), in addition to relaying audio.

| Command | Action | calli equivalent |
|---|---|---|
| `/call <number>` | place a call (`/dial` also works) | `calli dial <number> --yes` |
| `/answer` | answer an incoming call | `calli answer` |
| `/reject` | reject a ringing call | `calli hangup` while ringing |
| `/hangup` | end a dialing or active call | `calli hangup` |
| `/status` | calli and call state | `calli status` |
| `/help` | command list | |

Example notifications (built from `calli watch` events):

```text
📞 Incoming: +819012345678
Answer: /answer  Reject: /reject
🔊 Call started: +819012345678 (relayed to this voice chat; hang up: /hangup)
📴 Call ended: +819012345678 (1m23s)
```

- Anyone who can post in the chat can use the commands. Restrict access with
  chat membership or channel permissions if needed. Note that commands can
  place calls to real phone numbers.
- calli does not answer automatically (by design). Use `/answer`.
- The control socket is `CALLI_SOCKET`, else calli's default path. It can also
  be set with `--calli-socket`. Use `--no-commands` for audio only.

## Requirements

- calli side
  - `phoned --backend hfp --audio` is running
  - `calli audio` is running (default `ws://127.0.0.1:8765/ws`)
  - PCM flows once the call is `active`
  - calli protects `/ws` with a per-start token. Append `?token=<token>` to
    `CALLI_AUDIO_URL` / `--calli-url`, or start `calli audio --token <token>`
    and use that value
- this project
  - Python 3.11 or newer
  - [uv](https://docs.astral.sh/uv/) (recommended) or pip
- Telegram
  - `api_id` / `api_hash` (https://my.telegram.org/apps)
  - a **user account** that can join calls (bots cannot join voice calls)
  - a group / channel with a voice chat already started
- Discord
  - a bot token
  - the server ID the bot was invited to, and a voice channel ID
  - `Connect` / `Speak` permissions for the bot

## Install

```sh
cd path/to/calli-bridge

# for Telegram
uv sync --extra telegram

# for Discord
uv sync --extra discord

# both
uv sync --extra telegram --extra discord
```

With pip:

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[telegram]'
```

## Check the calli side first

In the calli repository:

```sh
cd path/to/calli
cargo build --release

# terminal 1
./target/release/phoned --backend hfp --audio

# terminal 2
./target/release/calli audio
```

Check connectivity from calli-bridge:

```sh
cd path/to/calli-bridge
uv run calli-bridge probe
```

Example output:

```text
calli:  ws://127.0.0.1:8765/ws
status: waiting for an active call
audio:  0 frames in 5.0s (0.0s)
hint: audio only flows while a call is active; ...
```

Once you dial or answer and the call becomes `active`, `status` changes to
`in call (audio bridge connected)` and the frame count grows.

### Trying audio without an account (loopback)

```sh
uv run calli-bridge loopback --seconds 10
```

- the other party hears a 440 Hz tone
- the number of frames and the level (dBFS) coming back from the phone are
  logged
- run it while the call is `active`

This checks the HFP audio path itself. If it works, the calli side is ready
before configuring Telegram / Discord.

## Telegram

### 1. API keys and account

Get `api_id` and `api_hash` from https://my.telegram.org/apps.

### 2. Start a voice chat

Start a voice chat in the target group / channel and add the account you will
use. Bots cannot join voice calls, so this adapter joins as a **user account**.

### 3. Start

```sh
export TELEGRAM_API_ID=123456
export TELEGRAM_API_HASH=abcdef0123456789
export TELEGRAM_CHAT_ID=-1001234567890   # or @username

uv run --extra telegram calli-bridge telegram
```

The first run asks for a phone number, a confirmation code and, if enabled,
two-step verification. Login data is stored in `calli-bridge.session`
(gitignored. **This is a credential: never commit or share it**).

After startup, dial or answer on the calli side:

```sh
./target/release/calli dial +819012345678 --yes
```

If `calli-bridge` logs `telegram ready` and frame counts, audio is being
relayed. You can also send `/call +819012345678` in the same group's chat
(see `docs/telegram.md`).

### Notes

- **You need two Telegram accounts: one for the bridge and one for listening.**
  An account can join the same call from only one place; joining from the app
  with the bridge's account kicks the bridge out.
- Two ways to listen: the group voice chat (`--chat-id`), or 1-to-1 mode
  (`--call-user`) where the bridge calls you once the phone call connects.
  For experiments with a single account there is also `--join-as` (join as a
  channel). See `docs/telegram.md` for details.
- If no voice chat is running, the bridge starts one (requires permission).
- Check that the account is not muted or restricted from speaking.
- PyTgCalls is LGPL-3.0. It is used as an unmodified runtime dependency.

## Discord

### 1. Create a bot

Create a bot in the Discord Developer Portal, enable the `bot` and
`applications.commands` scopes, grant `Connect` / `Speak` / `Send Messages`, and
invite it to your server. Get the voice channel ID and the server (guild) ID
with "Copy ID" from the right-click menu after enabling Developer Mode.

### 2. Start

```sh
export DISCORD_BOT_TOKEN=...
export DISCORD_GUILD_ID=123456789012345678
export DISCORD_VOICE_CHANNEL_ID=234567890123456789

uv run --extra discord calli-bridge discord
```

The bot joins the voice channel and plays calli's audio. Slash commands such as
`/call` are registered on that server, and notifications are posted in the voice
channel's chat (`DISCORD_TEXT_CHANNEL_ID` changes this). Receiving uses
`discord-ext-voice-recv` (stable discord.py is send-only).

### Notes

- Discord is fixed at 48 kHz / stereo. Audio is converted from calli's 16 kHz /
  mono.
- Discord voice uses DAVE (end-to-end encryption). discord.py encrypts outgoing
  audio, but `discord-ext-voice-recv` 0.5.2 does not decrypt received DAVE. The
  adapter decrypts received audio with discord.py's DAVE session (`davey`) in
  `discord_voice.install_dave_receive`.
- When several people speak at once, each speaker is buffered separately and
  mixed before being sent to the phone.

## Audio format

| Segment | Format |
|---|---|
| `calli audio` ↔ this adapter | 16 kHz mono s16le, 20 ms = 320 samples = 640 bytes |
| this adapter → Telegram | 48 kHz stereo s16le, 10 ms = 1920 bytes (WebRTC unit) |
| Telegram → this adapter | 48 kHz stereo s16le (per participant; mixed down to 16 kHz) |
| this adapter ↔ Discord | 48 kHz stereo s16le, 20 ms = 3840 bytes |

Resampling uses a 48-tap windowed-sinc (polyphase) filter. It removes content
above 8 kHz when going 48k→16k to prevent aliasing, and suppresses images when
going 16k→48k. Filter state is carried across 20 ms frames, so there are no
clicks at frame boundaries.

Opus encoding / decoding is handled by the Telegram and Discord libraries.

## Code layout

```text
src/calli_bridge/
├─ cli.py           # probe / loopback / telegram / discord
├─ calli.py         # calli audio WebSocket client (reconnect, state, chunking)
├─ control.py       # phoned control-socket client (dial/answer/hangup/watch)
├─ commands.py      # shared chat commands /call /answer /reject /hangup /status and notifications
├─ bridge.py        # moves PCM both ways every 20 ms
├─ audio.py         # PCM constants, resampler, mixer, stereo conversion, tone generation
├─ loopback.py      # account-free verification transport
├─ telegram.py      # Telethon + PyTgCalls
└─ discord_voice.py # discord.py + discord-ext-voice-recv
tests/              # resampler, mixer, WebSocket, bridge, commands, DAVE tests
docs/               # Telegram / Discord details and troubleshooting
```

Implementing `AudioTransport` in `transport.py` lets another call platform
(SIP, WebRTC, ...) plug into the same bridge.

## Feedback on calli (evaluating it as a general-purpose CLI)

Notes from using it from a separate project. Real-account calls are unverified,
but it was possible to build the whole bridge using only calli's public
interface.

**What worked well**

- Audio through `calli audio`'s WebSocket and control through the documented
  control socket (NDJSON) were enough; no calli Rust crates were needed. The
  adapter boundary works for another language and another repository.
- The fixed 16 kHz mono / 640 bytes / 20 ms format is easy to reason about and
  made frame handling simple.
- `calli audio` waits until the call is `active`, so the adapter only has to
  stream audio without polling call state.
- `calli audio --listen` and `CALLI_SOCKET` are separate, which made it easy to
  build a fake test environment.

**Nice to have**

- machine-readable state events on the audio WebSocket (for example
  `{"event":"call_active",...}`) so Telegram / Discord can join and leave
  automatically. The current text status is human-friendly but has to be parsed.
- multiple clients (browser and adapter at the same time). Currently one client
  only.
- an option for compressed audio such as Opus. PCM is easy to implement but
  uses a lot of bandwidth on WAN links.
- specifying the `calli audio` target via environment variable as well as CLI
  flags (`CALLI_AUDIO_URL`), which is easier to use from containers and systemd.

## Tests

```sh
uv run --extra dev pytest
```

No real account or call is required. The manual E2E test with calli's simulated
audio is in `docs/troubleshooting.md`.

## Security and limitations

- `calli audio` assumes a token-protected listener bound to `127.0.0.1`. Do not
  expose it directly to a LAN. For another machine, use an SSH tunnel.
- The Telegram session file and the Discord bot token are credentials. Never
  commit or share them. A dedicated Telegram account is recommended.
- `calli audio` supports one client at a time. Close any browser tab using it.
- While the call is not `active`, no audio flows (silence is sent to the chat
  side).
- Anyone who can post in the chat can place calls to real phone numbers with the
  chat commands. Restrict chat membership or channel permissions if needed.
- There is no automatic join / leave. Start `calli-bridge` and keep it running
  when you begin a call.
- Echo cancellation, Opus tuning and long-session stability are unimplemented /
  unverified.

## Contributing

Contributions are welcome in English or Japanese. See calli's
[CONTRIBUTING.md](https://github.com/sunoi221/calli/blob/main/CONTRIBUTING.md) for
shared policies.

## License

Apache-2.0 (see `LICENSE`).

Main runtime dependencies:

| Dependency | License |
|---|---|
| websockets | BSD-3-Clause |
| Telethon | MIT |
| PyTgCalls / NTgCalls | LGPL-3.0 |
| discord.py | MIT |
| discord-ext-voice-recv | MIT |
| davey | MIT |
| PyNaCl | Apache-2.0 |

See `THIRD_PARTY_NOTICES.md` for details. LGPL libraries are imported as
unmodified runtime dependencies and are not included in this project's code.
