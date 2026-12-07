"""Command line: ``mediascribe serve [--transport stdio|http]`` and ``doctor``.

In stdio mode stdout belongs to the MCP protocol: everything else goes to stderr.
"""

import argparse
import json
import os
import signal
import sys
from types import FrameType

from .config import Settings, _is_loopback, load_settings
from .errors import ConfigError
from .logging_setup import configure_logging, logger


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mediascribe", description="MCP server for transcribing media (YouTube, local files)."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the MCP server")
    serve.add_argument("--transport", choices=["stdio", "http"], default=None)
    sub.add_parser("doctor", help="print the server status as JSON and exit")
    cache = sub.add_parser("cache", help="inspect or clean the transcript cache")
    cache_sub = cache.add_subparsers(dest="cache_command", required=True)
    cache_sub.add_parser("stats", help="print cache statistics as JSON")
    prune = cache_sub.add_parser("prune", help="remove old cached transcripts")
    prune.add_argument("--older-than", type=_positive_float, metavar="DAYS", default=None)
    prune.add_argument("--max-mb", type=_positive_float, metavar="N", default=None)
    prune.add_argument("--max-entries", type=_positive_int, metavar="N", default=None)
    prune.add_argument("--all", action="store_true", help="remove every cached transcript")
    prune.add_argument("--dry-run", action="store_true", help="only report what would go")
    return parser


def _positive_float(value: str) -> float:
    number = float(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be greater than 0")
    return number


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _cache_command(args: argparse.Namespace, settings: Settings) -> int:
    from .store import cache_stats, foreign_entries, prune_cache

    root = settings.cache_dir
    if args.cache_command == "stats":
        print(json.dumps(cache_stats(root), indent=2))
        return 0
    if args.all and foreign_entries(root) and not cache_stats(root)["entries"]:
        print(
            f"Refusing --all: {root / 'transcripts'} has entries but none look like "
            "cached transcripts. Is MEDIASCRIBE_CACHE_DIR pointing at the right folder?",
            file=sys.stderr,
        )
        return 2
    days = args.older_than if args.older_than is not None else settings.cache_ttl_days
    max_mb = args.max_mb if args.max_mb is not None else settings.cache_max_mb
    max_entries = args.max_entries if args.max_entries is not None else settings.cache_max_entries
    result = prune_cache(
        root,
        ttl_s=days * 86400,
        max_bytes=int(max_mb * 1024 * 1024),
        max_entries=max_entries,
        clear_all=args.all,
        dry_run=args.dry_run,
    )
    summary = {
        "cache_dir": str(root),
        "dry_run": args.dry_run,
        "all": args.all,
        "files_removed": result.files,
        "videos_removed": result.videos,
        "failed": result.failed,
        "mb_freed": round(result.bytes / (1024 * 1024), 3),
    }
    print(json.dumps(summary, indent=2))
    return 0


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
        if args.command == "cache":
            return _cache_command(args, settings)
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
        # e.g. an unwritable MEDIASCRIBE_CACHE_DIR: a clean message, never a traceback.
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
