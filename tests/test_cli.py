import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from mediascribe_mcp import cli

TOKEN = "k" * 40


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for key in list(os.environ):
        if key.startswith("MEDIASCRIBE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("MEDIASCRIBE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("MEDIASCRIBE_WHISPER_BACKEND", "off")
    # Never replace pytest's own SIGINT/SIGTERM handling in-process.
    monkeypatch.setattr(cli, "install_signal_handlers", lambda: None)


def test_http_flag_without_token_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["serve", "--transport", "http"]) == 2
    captured = capsys.readouterr()
    assert "MEDIASCRIBE_AUTH_TOKEN" in captured.err
    assert captured.out == ""


def test_http_env_without_token_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("MEDIASCRIBE_TRANSPORT", "http")
    assert cli.main(["serve"]) == 2
    assert "MEDIASCRIBE_AUTH_TOKEN" in capsys.readouterr().err


def test_doctor_prints_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setenv("MEDIASCRIBE_AUTH_TOKEN", TOKEN)
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    data = json.loads(out)
    assert data["transport"] == "stdio"
    assert data["whisper_backend"] is None
    assert data["cached_transcripts"] == 0
    assert TOKEN not in out


def test_doctor_does_not_touch_cache_work_dir(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    leftover = tmp_path / "cache" / "work" / "in-flight.wav"
    leftover.parent.mkdir(parents=True)
    leftover.write_bytes(b"x")
    assert cli.main(["doctor"]) == 0
    assert leftover.exists()  # a running server's download must survive doctor


def test_invalid_config_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("MEDIASCRIBE_PLAYLIST_LIMIT", "500")
    assert cli.main(["doctor"]) == 2
    assert "MEDIASCRIBE_PLAYLIST_LIMIT" in capsys.readouterr().err


def test_exposed_http_warns(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ran: list[str] = []
    from mediascribe_mcp import server

    monkeypatch.setattr(server, "run", lambda mcp, settings: ran.append(settings.host))
    monkeypatch.setenv("MEDIASCRIBE_AUTH_TOKEN", TOKEN)
    monkeypatch.setenv("MEDIASCRIBE_HOST", "0.0.0.0")
    assert cli.main(["serve", "--transport", "http"]) == 0
    assert ran == ["0.0.0.0"]
    err = capsys.readouterr().err
    assert "exposed without TLS; put it behind a reverse proxy" in err
    assert TOKEN not in err


def test_stdio_nothing_on_stdout_before_protocol(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("MEDIASCRIBE_")}
    env.update(
        {
            "MEDIASCRIBE_CACHE_DIR": str(tmp_path / "cache"),
            "MEDIASCRIBE_WHISPER_BACKEND": "off",
            "MEDIASCRIBE_LOG_LEVEL": "debug",
        }
    )
    discover = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "server/discover",
        "params": {
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientCapabilities": {},
            }
        },
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "mediascribe_mcp.cli", "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        cwd=tmp_path,
    )
    try:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write((json.dumps(discover) + "\n").encode())
        proc.stdin.flush()
        first = proc.stdout.readline()
        msg = json.loads(first)
        assert msg["jsonrpc"] == "2.0" and msg["id"] == 1
        server_info = msg["result"]["_meta"]["io.modelcontextprotocol/serverInfo"]
        assert server_info["name"] == "mediascribe"
    finally:
        proc.kill()
        proc.communicate(timeout=10)


@pytest.mark.parametrize(
    "env", [{"MEDIASCRIBE_MAX_CONCURRENT_JOBS": "0"}, {"MEDIASCRIBE_PORT": "70000"}]
)
def test_out_of_range_config_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], env: dict[str, str]
) -> None:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert cli.main(["serve"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("Configuration error:") and "Traceback" not in err


def test_unusable_cache_dir_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("MEDIASCRIBE_CACHE_DIR", str(blocker / "cache"))  # parent is a file
    assert cli.main(["serve"]) == 2
    assert capsys.readouterr().err.startswith("Configuration error:")
