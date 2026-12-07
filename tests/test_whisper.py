import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from mediascribe_mcp import whisper
from mediascribe_mcp.config import load_settings
from mediascribe_mcp.errors import ConfigError, NotAvailableError, TimeoutExceededError
from mediascribe_mcp.whisper import local as local_mod
from mediascribe_mcp.whisper import worker
from mediascribe_mcp.whisper.local import LocalBackend
from mediascribe_mcp.whisper.remote import RemoteBackend, compress_opus


def _settings(**env: str):
    return load_settings({f"MEDIASCRIBE_{k.upper()}": v for k, v in env.items()})


def _only(monkeypatch: pytest.MonkeyPatch, *available: str) -> None:
    monkeypatch.setattr(whisper, "_importable", lambda name: name in available)


def test_select_off() -> None:
    assert whisper.select_backend(_settings(whisper_backend="off")) is None


def test_select_auto_prefers_mlx(monkeypatch: pytest.MonkeyPatch) -> None:
    _only(monkeypatch, "mlx_whisper", "faster_whisper")
    b = whisper.select_backend(_settings())
    assert isinstance(b, LocalBackend) and b.engine == "mlx"


def test_select_auto_falls_back_to_faster(monkeypatch: pytest.MonkeyPatch) -> None:
    _only(monkeypatch, "faster_whisper")
    b = whisper.select_backend(_settings())
    assert isinstance(b, LocalBackend) and b.engine == "faster"


def test_select_auto_remote_then_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _only(monkeypatch)
    assert whisper.select_backend(_settings()) is None
    b = whisper.select_backend(_settings(whisper_remote_url="https://w.example.com/"))
    assert isinstance(b, RemoteBackend) and b.url == "https://w.example.com"


def test_explicit_backend_missing_package(monkeypatch: pytest.MonkeyPatch) -> None:
    _only(monkeypatch)
    with pytest.raises(ConfigError):
        whisper.select_backend(_settings(whisper_backend="mlx"))


def test_compute_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _only(monkeypatch, "faster_whisper")
    cpu = whisper.select_backend(_settings(whisper_device="cpu"))
    auto = whisper.select_backend(_settings())
    cuda = whisper.select_backend(_settings(whisper_device="cuda"))
    custom = whisper.select_backend(_settings(whisper_compute="int8_float16"))
    assert [b.compute for b in (cpu, auto, cuda, custom)] == [  # type: ignore[union-attr]
        "int8",
        "int8",
        "float16",
        "int8_float16",
    ]


def test_mlx_repo_alias() -> None:
    assert worker.mlx_repo("large-v3-turbo") == "mlx-community/whisper-large-v3-turbo"
    assert worker.mlx_repo("org/custom") == "org/custom"
    assert worker.mlx_repo("base") == "mlx-community/whisper-base-mlx"


def _local(code: str) -> LocalBackend:
    return LocalBackend("faster", "x", "cpu", "int8", cmd=[sys.executable, "-c", code])


def test_local_timeout_kills() -> None:
    t = time.monotonic()
    with pytest.raises(TimeoutExceededError):
        _local("import time; time.sleep(30)").transcribe(Path("a.wav"), "pl", 1)
    assert time.monotonic() - t < 5


def test_local_parses_worker_json() -> None:
    out = {
        "language": "pl",
        "segments": [{"start": 1.5, "text": "hej"}],
        "source": "whisper-faster/x",
    }
    r = _local(f"import sys; sys.stdin.read(); print({json.dumps(out)!r})").transcribe(
        Path("a.wav"), "pl", 10
    )
    assert (r.language, r.source) == ("pl", "whisper-faster/x")
    assert [(s.start, s.text) for s in r.segments] == [(1.5, "hej")]


def test_local_nonzero_exit() -> None:
    with pytest.raises(NotAvailableError):
        _local("import sys; sys.exit(3)").transcribe(Path("a.wav"), "pl", 10)


def test_local_sends_request_on_stdin() -> None:
    code = (
        "import sys, json; r = json.load(sys.stdin);"
        "print(json.dumps({'language': r['lang'], 'source': r['engine'],"
        "'segments': [{'start': 0, 'text': r['audio']}]}))"
    )
    r = _local(code).transcribe(Path("a.wav"), "de", 10)
    assert r.language == "de" and r.segments[0].text == "a.wav"


def test_worker_ignores_stdout_noise(monkeypatch: pytest.MonkeyPatch) -> None:
    def noisy(req: dict, language: str | None) -> dict:  # type: ignore[type-arg]
        print("garbage {not json} 100%|####|")
        return {"segments": [], "language": "pl", "source": "whisper-faster/x"}

    monkeypatch.setattr(worker, "_run_faster", noisy)
    out = io.StringIO()
    stdin = io.StringIO(json.dumps({"engine": "faster", "lang": "pl"}))
    assert worker.main(stdin, out) == 0
    assert json.loads(out.getvalue())["language"] == "pl"


def _verbose(lang: str = "pl") -> dict:  # type: ignore[type-arg]
    return {
        "language": lang,
        "segments": [{"start": 2.0, "text": " cześć "}, {"start": 3.0, "text": " "}],
    }


def _remote(handler, **kw):  # type: ignore[no-untyped-def]
    return RemoteBackend(
        "https://w.example.com/",
        "whisper-1",
        kw.get("token", "t"),
        transport=httpx.MockTransport(handler),
        compress=lambda p: p,
    )


def test_remote_parses_verbose_json(tmp_path: Path) -> None:
    seen: dict = {}  # type: ignore[type-arg]

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["auth"] = req.headers["authorization"]
        seen["body"] = req.content
        return httpx.Response(200, json=_verbose())

    audio = tmp_path / "a.opus"
    audio.write_bytes(b"x")
    r = _remote(handler).transcribe(audio, "pl", 10)
    assert seen["url"] == "https://w.example.com/v1/audio/transcriptions"
    assert seen["auth"] == "Bearer t"
    assert b'name="model"\r\n\r\nwhisper-1' in seen["body"]
    assert b'name="language"\r\n\r\npl' in seen["body"]
    assert [(s.start, s.text) for s in r.segments] == [(2.0, "cześć")]
    assert r.source == "whisper-remote/whisper-1"
    assert audio.exists()  # compress returned the input itself: not deleted


def test_remote_omits_language_for_auto(tmp_path: Path) -> None:
    seen: dict = {}  # type: ignore[type-arg]

    def handler(req: httpx.Request) -> httpx.Response:
        seen["body"] = req.content
        return httpx.Response(200, json=_verbose())

    audio = tmp_path / "a.opus"
    audio.write_bytes(b"x")
    _remote(handler).transcribe(audio, "auto", 10)
    assert b'name="language"' not in seen["body"]


def test_remote_response_too_large(tmp_path: Path) -> None:
    audio = tmp_path / "a.opus"
    audio.write_bytes(b"x")
    big = httpx.Response(200, content=b"x" * (20 * 1024 * 1024 + 1))
    with pytest.raises(NotAvailableError):
        _remote(lambda r: big).transcribe(audio, "pl", 10)


def test_remote_http_error_and_timeout(tmp_path: Path) -> None:
    audio = tmp_path / "a.opus"
    audio.write_bytes(b"x")
    with pytest.raises(NotAvailableError):
        _remote(lambda r: httpx.Response(500)).transcribe(audio, "pl", 10)

    def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=req)

    with pytest.raises(TimeoutExceededError):
        _remote(boom).transcribe(audio, "pl", 10)


def test_remote_deletes_compressed_file_next_to_input(tmp_path: Path) -> None:
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"x")
    made: list[Path] = []

    def compress(p: Path) -> Path:
        out = p.with_suffix(".opus")
        out.write_bytes(b"y")
        made.append(out)
        return out

    b = RemoteBackend(
        "https://w.example.com",
        "m",
        None,
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=_verbose())),
        compress=compress,
    )
    b.transcribe(audio, "pl", 10)
    assert made and not made[0].exists() and audio.exists()


def test_local_model_override_in_request() -> None:
    code = (
        "import json, sys; req = json.loads(sys.stdin.read()); "
        "print(json.dumps({'segments': [], 'language': 'en', "
        "'source': 'whisper-faster/' + req['model']}))"
    )
    b = _local(code)
    assert b.transcribe(Path("a.wav"), "en", 10).source == "whisper-faster/x"
    assert b.transcribe(Path("a.wav"), "en", 10, model="small").source == "whisper-faster/small"


def test_remote_model_override(tmp_path: Path) -> None:
    bodies: list[bytes] = []

    def handler(req: httpx.Request) -> httpx.Response:
        bodies.append(req.content)
        return httpx.Response(200, json=_verbose())

    audio = tmp_path / "a.opus"
    audio.write_bytes(b"x")
    r = _remote(handler).transcribe(audio, "pl", 10, model="whisper-large")
    assert b'name="model"\r\n\r\nwhisper-large' in bodies[0]
    assert r.source == "whisper-remote/whisper-large"


def test_allowed_models_per_backend(tmp_path: Path) -> None:
    remote = _settings(
        whisper_backend="remote",
        whisper_remote_url="https://w.example.com",
        whisper_models="whisper-large,whisper-1",
    )
    backend = whisper.select_backend(remote)
    # Remote: the default is the remote model name, not MEDIASCRIBE_WHISPER_MODEL.
    assert whisper.allowed_models(remote, backend) == ["whisper-1", "whisper-large"]
    assert whisper.allowed_models(remote, None) == []
    assert whisper.model_of("whisper-mlx/large-v3-turbo") == "large-v3-turbo"
    assert whisper.model_of("whisper-faster/org/repo") == "org/repo"
    assert whisper.model_of("youtube-captions-auto") is None


# --- hardening -----------------------------------------------------------------


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _wait_dead(pid: int) -> bool:
    for _ in range(50):
        if not _alive(pid):
            return True
        time.sleep(0.1)
    return False


def test_interrupt_during_communicate_kills_group(monkeypatch: pytest.MonkeyPatch) -> None:
    killed: list[int] = []
    real_kill = local_mod.kill_group

    def spy(proc):  # type: ignore[no-untyped-def]
        killed.append(proc.pid)
        real_kill(proc)

    def boom(self, *a, **k):  # type: ignore[no-untyped-def]
        raise KeyboardInterrupt

    monkeypatch.setattr(local_mod, "kill_group", spy)
    monkeypatch.setattr(subprocess.Popen, "communicate", boom)
    with pytest.raises(KeyboardInterrupt):
        _local("import time; time.sleep(30)").transcribe(Path("a.wav"), "pl", 10)
    assert len(killed) == 1 and _wait_dead(killed[0])


def test_timeout_kills_grandchild(tmp_path: Path) -> None:
    pidfile = tmp_path / "pid"
    code = (
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(60)\n"
    )
    with pytest.raises(TimeoutExceededError):
        _local(code).transcribe(Path("a.wav"), "pl", 2)
    assert _wait_dead(int(pidfile.read_text()))


def test_real_worker_entry_survives_fd1_noise(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(worker.TEST_HOOK_ENV, "1")
    proc = subprocess.run(
        [sys.executable, "-m", "mediascribe_mcp.whisper.worker"],
        input=json.dumps({"engine": "fake", "lang": "pl", "audio": "x"}),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["source"] == "fake/x"
    assert "NOISE-FROM-C-LIBRARY" in proc.stderr


@pytest.mark.parametrize("segments", ["abc", ["abc"], [1], [{"text": "x"}]])
def test_malformed_segments_are_not_available(tmp_path: Path, segments: object) -> None:
    out = {"language": "pl", "segments": segments, "source": "s"}
    with pytest.raises(NotAvailableError):
        _local(f"import sys; sys.stdin.read(); print({json.dumps(out)!r})").transcribe(
            Path("a.wav"), "pl", 10
        )
    audio = tmp_path / "a.opus"
    audio.write_bytes(b"x")
    resp = httpx.Response(200, json={"segments": segments})
    with pytest.raises(NotAvailableError):
        _remote(lambda r: resp).transcribe(audio, "pl", 10)


def test_timeout_kills_grandchild_after_leader_exited(tmp_path: Path) -> None:
    pidfile = tmp_path / "pid"
    code = (
        "import subprocess, sys\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
    )  # leader exits at once; the grandchild keeps stdout/stderr open
    with pytest.raises(TimeoutExceededError):
        _local(code).transcribe(Path("a.wav"), "pl", 2)
    assert _wait_dead(int(pidfile.read_text()))


def test_ffmpeg_path_interrupt_kills_group(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake = tmp_path / "bin" / "ffmpeg"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\nsleep 30\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    killed: list[int] = []
    real_kill = local_mod.kill_group

    def spy(proc):  # type: ignore[no-untyped-def]
        killed.append(proc.pid)
        real_kill(proc)

    def boom(self, *a, **k):  # type: ignore[no-untyped-def]
        raise KeyboardInterrupt

    monkeypatch.setattr(local_mod, "kill_group", spy)
    monkeypatch.setattr(subprocess.Popen, "communicate", boom)
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"x")
    with pytest.raises(KeyboardInterrupt):
        compress_opus(audio)
    assert len(killed) == 1 and _wait_dead(killed[0])


def test_worker_exits_when_server_dies(tmp_path: Path) -> None:
    """A worker whose parent is SIGKILLed exits by itself (parent-death watchdog).

    The test keeps the worker's stdin open, so it is not EOF that ends it.
    """
    read_fd, write_fd = os.pipe()
    pidfile = tmp_path / "worker.pid"
    parent_code = (
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-m', 'mediascribe_mcp.whisper.worker'],\n"
        f"    stdin={read_fd}, pass_fds=({read_fd},), start_new_session=True)\n"
        f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(60)\n"
    )
    parent = subprocess.Popen([sys.executable, "-c", parent_code], pass_fds=(read_fd,))
    os.close(read_fd)
    try:
        for _ in range(100):
            if pidfile.exists() and pidfile.read_text():
                break
            time.sleep(0.1)
        worker_pid = int(pidfile.read_text())
        time.sleep(1.5)  # the worker is up and blocked on stdin
        assert _alive(worker_pid)
        parent.kill()
        parent.wait()
        assert _wait_dead(worker_pid)
    finally:
        os.close(write_fd)
        parent.kill()
        parent.wait()


def test_kill_active_groups_kills_registered_subprocesses(tmp_path: Path) -> None:
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=subprocess.PIPE,
        start_new_session=True,
    )
    errors: list[BaseException] = []

    def run() -> None:
        try:
            local_mod.communicate_or_kill(proc, None, 30)
        except BaseException as e:  # pragma: no cover - reported below
            errors.append(e)

    import threading

    t = threading.Thread(target=run)
    t.start()
    for _ in range(50):
        if proc in local_mod._ACTIVE:
            break
        time.sleep(0.05)
    assert local_mod.kill_active_groups() == 1
    t.join(10)
    assert not t.is_alive() and not errors
    assert proc.returncode == -9
    assert proc not in local_mod._ACTIVE


def test_sigterm_handler_kills_subprocess_groups(tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    code = (
        "import subprocess, sys, threading, time\n"
        "from mediascribe_mcp import cli\n"
        "from mediascribe_mcp.whisper.local import communicate_or_kill\n"
        "cli.install_signal_handlers()\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],\n"
        "    stdout=subprocess.PIPE, start_new_session=True)\n"
        "threading.Thread(target=communicate_or_kill, args=(p, None, 60), daemon=True).start()\n"
        "time.sleep(0.5)\n"
        f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(60)\n"
    )
    server = subprocess.Popen([sys.executable, "-c", code])
    try:
        for _ in range(100):
            if pidfile.exists() and pidfile.read_text():
                break
            time.sleep(0.1)
        child = int(pidfile.read_text())
        assert _alive(child)
        server.terminate()
        assert server.wait(10) == 128 + 15
        assert _wait_dead(child)
    finally:
        server.kill()
        server.wait()


@pytest.mark.parametrize(
    ("reported", "requested", "expected"),
    [
        ("english", "auto", "en"),
        ("Polish", "auto", "pl"),
        ("en", "auto", "en"),
        ("pt-BR", "auto", "pt-br"),
        ("klingon", "auto", "und"),
        ("", "auto", "und"),
        (None, "de", "de"),
        (42, "auto", "und"),
    ],
)
def test_remote_language_code(reported: object, requested: str, expected: str) -> None:
    from mediascribe_mcp.whisper.remote import language_code

    assert language_code(reported, requested) == expected


def test_remote_result_language_is_iso(tmp_path: Path) -> None:
    body = {"language": "english", "segments": [{"start": 0.0, "text": "hi"}]}
    audio = tmp_path / "a.opus"
    audio.write_bytes(b"x")
    r = _remote(lambda req: httpx.Response(200, json=body)).transcribe(audio, "auto", 10)
    assert r.language == "en"
