# Bridging into Telegram calls

**English** | [日本語](ja/telegram.md)

Relays calli's phone audio into Telegram. Bots cannot join voice calls, so a
**user account** (MTProto / Telethon) is used.

## First: you need two accounts

On Telegram, a single account can only be in the same call from **one place**.

- While the bridge is in a call as account A, joining from the Telegram app as
  the same account A kicks the bridge out (`The userbot is not in a call` in the
  log).
- Audio sent by your own account is not audible to that account.

So use a separate "bridge account" and "listener account". A sub-account (with
its own phone number) is recommended for the bridge, so your main account is not
driven by a userbot.

| Mode | Startup option | How to listen |
|---|---|---|
| Group (default) | `--chat-id` | Join the group voice chat. Several people can listen |
| 1-to-1 | `--call-user` | The bridge calls you privately once the phone call connects |
| Group + join as a channel (experimental) | `--chat-id` + `--join-as` | See "The join_as experiment" below |

## Requirements

- Python 3.11+
- `uv sync --extra telegram`
- `api_id` / `api_hash` from https://my.telegram.org/apps
- the bridge account is in the group and allowed to speak (group mode)
- if no voice chat is running, the bridge starts one (requires permission;
  otherwise start it manually first)
- on the calli side, `phoned --backend hfp --audio` and `phone audio` are running

## Start

```sh
export TELEGRAM_API_ID=123456
export TELEGRAM_API_HASH=abcdef0123456789
export TELEGRAM_CHAT_ID=-1001234567890   # or @username

uv run --extra telegram calli-bridge telegram
```

On the first run:

1. Enter the phone number
2. Enter the confirmation code sent by Telegram
3. Enter the password if two-step verification is enabled

On success, `calli-bridge.session` is created and reused afterwards.

Example startup log:

```text
INFO calli_bridge.telegram: joining Telegram voice chat -1001234567890
INFO calli_bridge.telegram: telegram ready (48000 Hz stereo); ...
INFO calli_bridge.bridge: calli=in call (audio bridge connected); ...
```

## 1-to-1 mode (`--call-user`)

```sh
export TELEGRAM_CALL_USER=@your_main_account   # listener (different from the bridge account)
unset TELEGRAM_CHAT_ID                         # optional: if set, commands are accepted in that group

uv run --extra telegram calli-bridge telegram
```

1. The listener sends `/call +81...` in a **private chat** with the bridge
   account (the listener is automatically allowed to use commands)
2. When the phone call connects, the bridge calls the listener on Telegram.
   Answering plays the other party's voice
3. When the phone call ends, the Telegram call ends too
4. Incoming call notifications also arrive in this private chat. Answering with
   `/answer` makes the Telegram call come in

- If the listener does not answer or rejects the Telegram call within 45 seconds,
  the listener is notified in the private chat (the phone call stays connected;
  `/hangup` ends it).
- Ending only the Telegram call also produces a notification.
- Having the listener message the bridge account first avoids problems with
  username resolution and call permissions.

## The join_as experiment (`--join-as`)

An experimental option for when you only have one account. The bridge joins the
voice chat as a **channel** managed by that account.

`TELEGRAM_JOIN_AS` takes the ID of a display identity Telegram allows in that
voice chat (the entries shown under "Choose a display name" in the app). A
channel you manage, or the group itself when you are an admin (joining as an
anonymous admin), are candidates. List the candidates with:

```sh
uv run --extra telegram calli-bridge telegram-chats --join-as-for <TELEGRAM_CHAT_ID>
```

List group and channel IDs with (run while the bridge is stopped, since it uses
the same session file):

```sh
uv run --extra telegram calli-bridge telegram-chats
```

```text
              id  kind     role    title
  -1001234567890  channel  owner   example-channel   ← TELEGRAM_JOIN_AS
  -1001234567891  group    owner   example-group     ← TELEGRAM_CHAT_ID
```

```sh
export TELEGRAM_CHAT_ID=-1001234567890      # the group with the voice chat
export TELEGRAM_JOIN_AS=@your_channel        # a channel you created

uv run --extra telegram calli-bridge -v telegram
```

Then join the same voice chat from the Telegram app **as the same account**.

- **If it works:** the bridge appears in the participant list under the channel
  name and you hear the other party in the app.
- **If it does not:** either the bridge or the app gets kicked out. If it is the
  bridge, the log shows `cannot send to Telegram` / `NOT in the call`.

**Experimental result (2026-12-11): it did not work with a single account.**
After the bridge joined as the group's own identity (anonymous admin), joining
from the app as the account immediately kicked the bridge out
(`The userbot is not in a call`). Telegram limits one connection per account to
the same voice chat, regardless of the display identity.

`--join-as` is still useful when running the bridge with a second account and
you want it to appear under a group or channel name.

## Starting a call

Dial or answer on the calli side:

```sh
./target/release/phone dial +819012345678 --yes
# or
./target/release/phone answer
```

When the phone call becomes `active`, the other party's voice flows to Telegram
and Telegram participants' voices flow to the other party.

### Controlling from chat commands

Send these messages in the same group's chat.

| Message | Action |
|---|---|
| `/call +819012345678` | place a call |
| `/answer` | answer an incoming call |
| `/reject` | reject a ringing call |
| `/hangup` | hang up |
| `/status` | calli and call state |
| `/help` | command list |

- Anyone who can post in the chat can use the commands. Restrict access with
  group membership or permissions if needed.
- Replies are posted by the bridge account as a reply to the message.
- Incoming calls, outgoing calls, call start and call end are announced in the
  group.

## How it works

- Opens an outgoing audio stream with
  `pytgcalls.MediaStream(ExternalMedia.AUDIO, AudioParameters(48000, 2))`
- Starts receiving with
  `pytgcalls.RecordStream(True, AudioParameters(48000, 2))`
- Received frames arrive via
  `filters.stream_frame(Direction.INCOMING, Device.MICROPHONE)` and are
  converted 48 kHz stereo → 48 kHz mono → 16 kHz mono before being sent to calli
- Received frames arrive per participant (per ssrc), so they are **mixed before**
  conversion
- 16 kHz mono frames from calli are converted 48 kHz mono → 48 kHz stereo and
  sent **in 10 ms (1920 byte) units** with
  `send_frame(chat_id, Device.MICROPHONE, pcm)`. NTgCalls passes external audio
  to WebRTC's `Add10MsData`, which only accepts 10 ms units
- Failures to send (for example the voice chat ended) and recovery are logged

## Limitations

- **The listener needs a Telegram account separate from the bridge** (see the
  top).
- 1-to-1 mode only calls outward from the bridge. It does not connect an
  incoming Telegram call to the phone.
- If the account is muted or banned from speaking, audio does not arrive.
- Telegram-side Opus encode / decode is left to PyTgCalls.
- One `calli-bridge` process handles one group or one user.
- Behavior with real accounts is unverified in this environment.

## Verification checklist

- [ ] `calli-bridge probe` connects to `phone audio`
- [ ] `calli-bridge loopback` round-trips audio with the phone
- [ ] the log shows `telegram ready`
- [ ] `/status` in the group gets a reply
- [ ] `/call <your other phone>` places a call and posts a notification
- [ ] while the phone call is `active`, the other party's voice is audible on Telegram
- [ ] speaking on Telegram reaches the other party
- [ ] `/hangup` ends the call and posts a "call ended" notification
- [ ] `calli-bridge` stays up after the call and works again on the next call
