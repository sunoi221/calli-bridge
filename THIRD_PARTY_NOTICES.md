# Third-party notices

This project is Apache-2.0. It does not vendor or copy the libraries below;
they are installed separately and used as runtime dependencies.

| Package | License | Use |
|---|---|---|
| `websockets` | BSD-3-Clause | WebSocket client for `calli audio` |
| `telethon` | MIT | Telegram MTProto client |
| `py-tgcalls` | LGPL-3.0 | Telegram group-call audio |
| `ntgcalls` | LGPL-3.0 | Native WebRTC/Opus layer used by PyTgCalls |
| `discord.py` | MIT | Discord gateway and voice sending |
| `discord-ext-voice-recv` | MIT | Discord voice receiving |
| `davey` | MIT | Discord DAVE (E2E encryption) support |
| `PyNaCl` | Apache-2.0 | Discord voice encryption |

PyTgCalls and NTgCalls are LGPL-3.0. This project imports them as unmodified
runtime dependencies (dynamic linking / Python imports) and does not include
their source. If you redistribute a bundled build, review the LGPL obligations
for those libraries with your distribution method.

License texts are available from each upstream project:

- https://github.com/python-websockets/websockets
- https://codeberg.org/Lonami/Telethon
- https://github.com/pytgcalls/pytgcalls
- https://github.com/pytgcalls/ntgcalls
- https://github.com/Rapptz/discord.py
- https://github.com/imayhaveborkedit/discord-ext-voice-recv
- https://github.com/Snazzah/davey
- https://github.com/pyca/pynacl
