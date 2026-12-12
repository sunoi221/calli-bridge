# Bridging into Discord calls

**English** | [日本語](ja/discord.md)

Relays calli's phone audio into a Discord voice channel.

## Requirements

- Python 3.11+
- `uv sync --extra discord`
- a Discord bot token
- the server (guild) ID the bot was invited to
- a voice channel ID
- bot permissions: `Connect`, `Speak`, `Send Messages` (for notifications), and
  `Use Voice Activity` if needed
- invite scopes: `bot` and `applications.commands` (for slash commands)
- on the calli side, `phoned --backend hfp --audio` and `phone audio` are running

## Preparing the bot

1. Create an Application / Bot at
   https://discord.com/developers/applications
2. Copy the bot token (never show it to anyone)
3. In the OAuth2 URL Generator, select the `bot` and `applications.commands`
   scopes and `Connect` / `Speak` / `Send Messages`, then invite it to the
   server
4. In Discord settings → Advanced → enable Developer Mode
5. Right-click the server name and the voice channel → "Copy ID"

## Start

```sh
export DISCORD_BOT_TOKEN=...
export DISCORD_GUILD_ID=123456789012345678
export DISCORD_VOICE_CHANNEL_ID=234567890123456789
# optional: notification destination (defaults to the voice channel's chat)
# export DISCORD_TEXT_CHANNEL_ID=456789012345678901

uv run --extra discord calli-bridge discord
```

Example log:

```text
INFO calli_bridge.discord: registered 6 slash commands
INFO calli_bridge.discord: joining Discord voice channel 234567890123456789
INFO calli_bridge.discord: discord ready (48 kHz stereo, DAVE v1)
INFO calli_bridge.bridge: calli=in call (audio bridge connected); ...
```

## Controlling the phone from commands

Slash commands are registered **on that server only** at startup, so they are
available immediately.

| Command | Action |
|---|---|
| `/call number:<number>` | place a call |
| `/answer` | answer an incoming call |
| `/reject` | reject a ringing call |
| `/hangup` | hang up |
| `/status` | calli and call state |
| `/help` | command list |

- Any server member who can use the command can run it. To restrict access,
  adjust command permissions in Discord's Server Settings → Integrations.
- Incoming calls, outgoing calls, call start and call end are posted to the
  notification channel.
- When the call becomes `active`, audio flows to this voice channel
  automatically.

Example: answering a call

1. A notification "📞 Incoming: +81..." appears
2. `/answer`
3. The other party's voice plays in the voice channel. Use `/hangup` when done

## How it works

- Sending: implements `discord.AudioSource` and returns 48 kHz stereo s16le
  (3840 bytes) every 20 ms. `read()` is called from Discord's audio thread.
  The send queue is capped at 120 ms so clock drift does not accumulate latency.
- Receiving: uses `discord-ext-voice-recv`'s `VoiceRecvClient` and `AudioSink`.
  `AudioSink.write()` is called from another thread per speaker, so audio goes
  into per-speaker buffers (start playing after 40 ms, at most 100 ms).
- Every 20 ms, all speakers are mixed → converted to 16 kHz → chunked into
  640-byte frames and sent to calli.

## About DAVE (end-to-end encryption)

Discord voice is end-to-end encrypted with DAVE.

- Sending: discord.py 2.7+ encrypts with `davey` (works out of the box)
- Receiving: `discord-ext-voice-recv` 0.5.2 only removes transport encryption,
  so the Opus decoder would receive DAVE ciphertext and produce **noise or
  silence**

This adapter adds decryption in `install_dave_receive()` to voice-recv's receive
path (`PacketRouter.feed_rtp`), decrypting per speaker with the DAVE session
held by discord.py before Opus decoding.

- Unencrypted frames (for example during migration) and silence frames pass
  through
- Packets with no key yet or an unknown speaker are dropped (Opus loss
  concealment covers the gap)
- With `-v`, it logs `DAVE receive: N decrypted, ...` every 5 seconds and warns
  if decryption keeps failing

```sh
uv pip list | grep -Ei 'discord|davey|pynacl'
```

**Pin `davey` to 0.1.x** (already pinned to `<0.2` in `pyproject.toml`).
davey 0.2 requires `prepare_transition` / `execute_transition` calls when keys
rotate, but discord.py 2.7 never calls them. The DAVE session then never becomes
ready (`DAVE v1 NOT ready` in the log), discord.py sends the bot's audio
unencrypted, and Discord drops it. Participants hear nothing.

voice-recv stops its whole receive thread after one Opus decode failure, so this
adapter replaces that one packet with silence and keeps receiving.

## Limitations

- The bot joins only one voice channel.
- DAVE receive decryption hooks into voice-recv internals
  (`PacketRouter.feed_rtp`). Once voice-recv supports DAVE officially, the hook
  becomes unnecessary.
- Behavior with real accounts is unverified in this environment.
- It is affected by Discord specification changes (such as DAVE).

## Verification checklist

- [ ] `calli-bridge probe` connects to `phone audio`
- [ ] `calli-bridge loopback` round-trips audio with the phone
- [ ] the log shows `discord ready` (`DAVE v1` or `off`)
- [ ] `/status` gets a reply
- [ ] `/call <your other phone>` places a call and posts a notification
- [ ] while the phone call is `active`, the other party's voice is audible on Discord
- [ ] speaking on Discord reaches the other party (`-v` shows the `DAVE receive`
      decrypted count increasing)
- [ ] with two people speaking at once, both voices reach the phone
- [ ] `/hangup` ends the call and posts a "call ended" notification
- [ ] `calli-bridge` stays up after the call and works again on the next call
