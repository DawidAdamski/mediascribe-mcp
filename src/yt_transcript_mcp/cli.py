"""Command line: ``yt-transcript-mcp serve [--transport stdio|http]`` and ``doctor``.

In stdio mode stdout belongs to the MCP protocol: everything else goes to stderr.
"""

import argparse
import os
import signal
import sys
from types import FrameType

from .config import _is_loopback, load_settings
from .errors import ConfigError
from .logging_setup import configure_logging, logger


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="yt-transcript-mcp", description="MCP server for YouTube transcripts."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the MCP server")
    serve.add_argument("--transport", choices=["stdio", "http"], default=None)
    sub.add_parser("doctor", help="print the server status as JSON and exit")
    return parser


def _on_shutdown_signal(signum: int, frame: FrameType | None) -> None:
    """Kill running Whisper/ffmpeg process groups, then exit at once.

    The subprocesses lead their own sessions, so they would otherwise outlive
    the server. Cache writes are atomic and work dirs of a dead pid are removed
    at the next start-up, so an immediate exit loses nothing but running jobs.
    """
    from .whisper.local import kill_active_groups

    kill_active_groups()
    os._exit(128 + signum)


def install_signal_handlers() -> None:
    """SIGTERM/SIGINT handlers for ``serve``. With HTTP, uvicorn installs its own
    for a graceful shutdown and re-raises the signal afterwards, which ends here."""
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, _on_shutdown_signal)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    overrides = {}
    if args.command == "serve" and args.transport:
        overrides["TRANSPORT"] = args.transport  # merged before validation
    try:
        settings = load_settings(overrides=overrides)
        token = settings.auth_token.get_secret_value() if settings.auth_token else None
        remote = settings.whisper_remote_token
        configure_logging(
            settings.log_level,
            secrets=[token, remote.get_secret_value() if remote else None],
        )
        # Imported late: the MCP stack is only needed once settings are valid.
        from . import server

        if args.command == "doctor":
            print(server.doctor_status(settings).model_dump_json(indent=2))
            return 0
        mcp = server.build_server(settings)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        # e.g. an unwritable YTMCP_CACHE_DIR: a clean message, never a traceback.
        print(f"Configuration error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    if (
        settings.transport == "http"
        and not _is_loopback(settings.host)
        and not settings.in_container
    ):
        logger.warning(
            "HTTP server on %s is exposed without TLS; put it behind a reverse proxy",
            settings.host,
        )
    install_signal_handlers()
    server.run(mcp, settings)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
