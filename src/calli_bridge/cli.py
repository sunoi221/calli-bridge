"""Command line entry point for the example adapters."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time

from .audio import FRAME_MS
from .bridge import Bridge
from .calli import CalliAudio
from .commands import CallCommands, CallNotifier
from .control import CalliControl, default_socket_path

log = logging.getLogger("calli_bridge")

DEFAULT_CALLI_URL = "ws://127.0.0.1:8765/ws"


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)
    try:
        return asyncio.run(_run(args, parser))
    except KeyboardInterrupt:
        return 130
    except Exception as error:  # noqa: BLE001 - top-level reporting
        log.error("%s", error)
        return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="calli-bridge",
        description=(
            "Bridge calli's call audio (from `calli audio`) to a Telegram or "
            "Discord voice call. This is an example adapter, not part of calli."
        ),
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    parser.add_argument(
        "--calli-url",
        default=os.environ.get("CALLI_AUDIO_URL", DEFAULT_CALLI_URL),
        help=f"`calli audio` WebSocket (default: {DEFAULT_CALLI_URL})",
    )
    parser.add_argument(
        "--calli-socket",
        default=os.environ.get("CALLI_SOCKET"),
        help=f"phoned control socket for chat commands (default: {default_socket_path()})",
    )
    parser.add_argument(
        "--no-commands",
        action="store_true",
        help="audio only: no /call /answer /hangup commands or call notifications",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    probe = sub.add_parser(
        "probe",
        help="connect to `calli audio` and report its status (no chat account)",
    )
    probe.add_argument(
        "--seconds", type=float, default=5.0, help="how long to listen (default: 5)"
    )

    loop = sub.add_parser(
        "loopback",
        help="send a tone to the phone and log returned audio (no chat account)",
    )
    loop.add_argument("--tone-hz", type=float, default=440.0)
    loop.add_argument(
        "--seconds", type=float, default=0.0, help="0 means run until Ctrl-C"
    )

    telegram = sub.add_parser(
        "telegram", help="bridge to a Telegram group voice chat (user account)"
    )
    telegram.add_argument(
        "--api-id", default=os.environ.get("TELEGRAM_API_ID"), help="MTProto api_id"
    )
    telegram.add_argument(
        "--api-hash",
        default=os.environ.get("TELEGRAM_API_HASH"),
        help="MTProto api_hash",
    )
    telegram.add_argument(
        "--session",
        default=os.environ.get("TELEGRAM_SESSION", "calli-bridge"),
        help="Telethon session file name (default: calli-bridge)",
    )
    telegram.add_argument(
        "--chat-id",
        default=os.environ.get("TELEGRAM_CHAT_ID"),
        help="group/channel id or @username whose voice chat the bridge joins "
        "(group mode), or where commands go (private mode)",
    )
    telegram.add_argument(
        "--join-as",
        default=os.environ.get("TELEGRAM_JOIN_AS"),
        help="group mode: join the voice chat as this channel (@username or id) "
        "that the account owns",
    )
    telegram.add_argument(
        "--call-user",
        default=os.environ.get("TELEGRAM_CALL_USER"),
        help="private mode: place a one-to-one Telegram call to this user "
        "(@username or id) while the phone call is active",
    )

    chats = sub.add_parser(
        "telegram-chats",
        help="list the Telegram account's groups and channels with their ids",
    )
    for name, env, text in (
        ("--api-id", "TELEGRAM_API_ID", "MTProto api_id"),
        ("--api-hash", "TELEGRAM_API_HASH", "MTProto api_hash"),
    ):
        chats.add_argument(name, default=os.environ.get(env), help=text)
    chats.add_argument(
        "--join-as-for",
        metavar="CHAT",
        help="instead, list the identities allowed to join CHAT's voice chat",
    )
    chats.add_argument(
        "--session",
        default=os.environ.get("TELEGRAM_SESSION", "calli-bridge"),
        help="Telethon session file name (default: calli-bridge)",
    )

    discord_parser = sub.add_parser(
        "discord", help="bridge to a Discord voice channel (bot account)"
    )
    discord_parser.add_argument(
        "--token",
        default=os.environ.get("DISCORD_BOT_TOKEN"),
        help="bot token",
    )
    discord_parser.add_argument(
        "--guild-id",
        default=os.environ.get("DISCORD_GUILD_ID"),
        help="guild (server) id",
    )
    discord_parser.add_argument(
        "--channel-id",
        default=os.environ.get("DISCORD_VOICE_CHANNEL_ID"),
        help="voice channel id",
    )
    discord_parser.add_argument(
        "--notify-channel-id",
        default=os.environ.get("DISCORD_TEXT_CHANNEL_ID"),
        help="text channel for call notifications (default: the voice channel's chat)",
    )
    return parser


async def _run(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if args.command == "probe":
        return await _probe(args)
    if args.command == "loopback":
        return await _loopback(args)
    if args.command == "telegram":
        return await _telegram(args, parser)
    if args.command == "discord":
        return await _discord(args, parser)
    if args.command == "telegram-chats":
        return await _telegram_chats(args, parser)
    parser.error(f"unknown command {args.command!r}")
    return 2


async def _probe(args: argparse.Namespace) -> int:
    calli = CalliAudio(args.calli_url, queue_frames=16)
    task = asyncio.create_task(calli.run(), name="calli-probe")
    frames = 0
    started = time.monotonic()
    try:
        async with asyncio.timeout(max(args.seconds, 0.1)):
            async for _frame in calli.frames():
                frames += 1
    except TimeoutError:
        pass
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await calli.close()

    seconds = time.monotonic() - started
    print(f"calli:  {args.calli_url}")
    print(f"status: {calli.status}")
    print(
        f"audio:  {frames} frames in {seconds:.1f}s ({frames * FRAME_MS / 1000:.1f}s)"
    )
    if frames == 0:
        print(
            "hint: audio only flows while a call is active; dial or answer, "
            "and keep `calli audio` running."
        )
    return 0


async def _loopback(args: argparse.Namespace) -> int:
    from .loopback import LoopbackTransport

    transport = LoopbackTransport(tone_hz=args.tone_hz)
    bridge = Bridge(CalliAudio(args.calli_url), transport)
    if args.seconds > 0:
        try:
            async with asyncio.timeout(args.seconds):
                await bridge.run()
        except TimeoutError:
            pass
    else:
        await bridge.run()
    return 0


async def _telegram(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    try:
        from .telegram import TelegramTransport
    except ImportError as error:  # pragma: no cover - depends on extras
        parser.error(
            f"Telegram dependencies are missing ({error}); "
            "run `uv sync --extra telegram`"
        )
        return 2

    api_id = _required_int(args.api_id, "TELEGRAM_API_ID", "--api-id", parser)
    api_hash = _required(args.api_hash, "TELEGRAM_API_HASH", "--api-hash", parser)
    if not args.chat_id and not args.call_user:
        parser.error(
            "--chat-id (group voice chat) or --call-user (private call) is required "
            "(or set TELEGRAM_CHAT_ID / TELEGRAM_CALL_USER)"
        )
    if args.join_as and args.call_user:
        parser.error(
            "--join-as is for group voice chats; it cannot be used with --call-user"
        )

    commands, notifier = _call_control(args)
    transport = TelegramTransport(
        api_id=api_id,
        api_hash=api_hash,
        session=args.session,
        # With --call-user the private call wins; --chat-id is then only where
        # commands and notifications go.
        chat_id=args.chat_id or None,
        commands=commands,
        join_as=args.join_as or None,
        call_user=args.call_user or None,
    )
    bridge = Bridge(CalliAudio(args.calli_url), transport, notifier=notifier)
    await bridge.run()
    return 0


async def _telegram_chats(
    args: argparse.Namespace, parser: argparse.ArgumentParser
) -> int:
    try:
        from telethon import TelegramClient

        from .telegram import join_as_options, list_chats, parse_chat_id
    except ImportError as error:  # pragma: no cover - depends on extras
        parser.error(f"Telegram dependencies are missing ({error})")
        return 2
    api_id = _required_int(args.api_id, "TELEGRAM_API_ID", "--api-id", parser)
    api_hash = _required(args.api_hash, "TELEGRAM_API_HASH", "--api-hash", parser)
    app = TelegramClient(args.session, api_id, api_hash)
    await app.start()
    try:
        if args.join_as_for:
            await app.get_dialogs()
            options = await join_as_options(app, parse_chat_id(args.join_as_for))
            print(f"identities allowed to join the voice chat of {args.join_as_for}:")
            for peer_id, name in options:
                print(f"{peer_id:>16}  {name}")
            return 0
        rows = await list_chats(app)
    finally:
        await app.disconnect()
    print(f"{'id':>16}  {'kind':7}  {'role':6}  title")
    for chat_id, kind, role, title in sorted(rows, key=lambda r: (r[1], r[3])):
        print(f"{chat_id:>16}  {kind:7}  {role:6}  {title}")
    print()
    print(
        "TELEGRAM_CHAT_ID: a `group` row.  TELEGRAM_JOIN_AS: a `channel` row you own."
    )
    return 0


async def _discord(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    try:
        from .discord_voice import DiscordTransport
    except ImportError as error:  # pragma: no cover - depends on extras
        parser.error(
            f"Discord dependencies are missing ({error}); run `uv sync --extra discord`"
        )
        return 2

    token = _required(args.token, "DISCORD_BOT_TOKEN", "--token", parser)
    guild_id = _required_int(args.guild_id, "DISCORD_GUILD_ID", "--guild-id", parser)
    channel_id = _required_int(
        args.channel_id, "DISCORD_VOICE_CHANNEL_ID", "--channel-id", parser
    )

    notify_channel_id = (
        _required_int(
            args.notify_channel_id,
            "DISCORD_TEXT_CHANNEL_ID",
            "--notify-channel-id",
            parser,
        )
        if args.notify_channel_id
        else None
    )
    commands, notifier = _call_control(args)
    transport = DiscordTransport(
        token=token,
        guild_id=guild_id,
        channel_id=channel_id,
        commands=commands,
        notify_channel_id=notify_channel_id,
    )
    bridge = Bridge(CalliAudio(args.calli_url), transport, notifier=notifier)
    await bridge.run()
    return 0


def _call_control(
    args: argparse.Namespace,
) -> tuple[CallCommands | None, CallNotifier | None]:
    if args.no_commands:
        return None, None
    control = CalliControl(args.calli_socket)
    log.info("call commands use %s", control.socket_path)
    return CallCommands(control), CallNotifier(control)


def _required(value: str | None, env: str, flag: str, parser) -> str:
    if value:
        return value
    parser.error(f"{flag} is required (or set {env})")
    raise AssertionError("unreachable")


def _required_int(value: str | int | None, env: str, flag: str, parser) -> int:
    text = _required(str(value) if value is not None else None, env, flag, parser)
    try:
        return int(text)
    except ValueError:
        parser.error(f"{flag} must be an integer, got {text!r}")
        raise AssertionError("unreachable")


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    # voice-recv logs every RTCP sender report (once a second) at INFO.
    # Harmless, but it buries the bridge's own diagnostics.
    if not verbose:
        logging.getLogger("discord.ext.voice_recv.reader").setLevel(logging.WARNING)
        logging.getLogger("discord.ext.voice_recv.gateway").setLevel(logging.WARNING)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
