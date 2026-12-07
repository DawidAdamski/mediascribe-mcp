import json
import os
import time
from pathlib import Path

import pytest

from mediascribe_mcp import cli

A, B, C = "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for key in list(os.environ):
        if key.startswith("MEDIASCRIBE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("MEDIASCRIBE_CACHE_DIR", str(tmp_path / "cache"))


def seed(tmp_path: Path, vid: str, age_days: float, size: int = 100) -> Path:
    folder = tmp_path / "cache" / "transcripts" / vid
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / "manual.en.json"
    f.write_text("x" * size)
    stamp = time.time() - age_days * 86400
    os.utime(f, (stamp, stamp))
    return f


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> dict:  # type: ignore[type-arg]
    assert cli.main(["cache", *argv]) == 0
    return json.loads(capsys.readouterr().out)  # type: ignore[no-any-return]


def test_stats_empty(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    out = run(capsys, "stats")
    assert out["entries"] == 0
    assert out["oldest_age_days"] is None
    assert out["cache_dir"] == str(tmp_path / "cache")


def test_stats(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    seed(tmp_path, A, 10, 1024 * 1024)
    seed(tmp_path, B, 2)
    out = run(capsys, "stats")
    assert out["entries"] == 2
    assert 1.0 <= out["total_mb"] < 1.01
    assert 9.9 < out["oldest_age_days"] < 10.1
    assert 1.9 < out["newest_age_days"] < 2.1


def test_prune_defaults_use_configured_ttl(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    old = seed(tmp_path, A, 40)
    new = seed(tmp_path, B, 1)
    out = run(capsys, "prune")
    assert out["files_removed"] == 1 and out["videos_removed"] == 1
    assert not old.exists() and new.exists()


def test_older_than(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    a = seed(tmp_path, A, 5)
    b = seed(tmp_path, B, 1)
    run(capsys, "prune", "--older-than", "3")
    assert not a.exists() and b.exists()


def test_max_mb(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    a = seed(tmp_path, A, 5, 700_000)
    b = seed(tmp_path, B, 1, 700_000)
    out = run(capsys, "prune", "--max-mb", "1")
    assert not a.exists() and b.exists()
    assert out["mb_freed"] > 0.6


def test_max_entries(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    a = seed(tmp_path, A, 5)
    b = seed(tmp_path, B, 3)
    c = seed(tmp_path, C, 1)
    run(capsys, "prune", "--max-entries", "2")
    assert not a.exists() and b.exists() and c.exists()


def test_all_clears_transcripts_but_not_work_dirs(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    seed(tmp_path, A, 1)
    seed(tmp_path, B, 1)
    work = tmp_path / "cache" / "work" / f"{os.getpid()}-deadbeef"
    work.mkdir(parents=True)
    (work / "audio.m4a").write_text("in flight")
    out = run(capsys, "prune", "--all")
    assert out["files_removed"] == 2 and out["all"] is True
    assert not any((tmp_path / "cache" / "transcripts").iterdir())
    assert (work / "audio.m4a").exists()


def test_dry_run_removes_nothing(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    f = seed(tmp_path, A, 40)
    out = run(capsys, "prune", "--dry-run")
    assert out["dry_run"] is True and out["files_removed"] == 1
    assert f.exists()
    out = run(capsys, "prune", "--all", "--dry-run")
    assert out["files_removed"] == 1 and f.exists()


def test_symlinked_video_dir_is_not_followed(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "manual.en.json"
    victim.write_text("keep me")
    os.utime(victim, (1, 1))
    (tmp_path / "cache" / "transcripts").mkdir(parents=True)
    (tmp_path / "cache" / "transcripts" / A).symlink_to(outside, target_is_directory=True)
    assert cli.main(["cache", "prune", "--all"]) == 2  # nothing cache-shaped: refused
    capsys.readouterr()
    run(capsys, "prune", "--older-than", "1", "--max-mb", "1", "--max-entries", "1")
    assert victim.read_text() == "keep me"
    assert run(capsys, "stats")["entries"] == 0


def test_symlinked_file_removes_link_not_target(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    target = tmp_path / "precious.txt"
    target.write_text("keep me")
    folder = tmp_path / "cache" / "transcripts" / A
    folder.mkdir(parents=True)
    (folder / "manual.en.json").symlink_to(target)
    run(capsys, "prune", "--all")
    assert target.read_text() == "keep me"
    assert not (folder / "manual.en.json").is_symlink()


def test_symlinked_transcripts_root_is_ignored(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    outside = tmp_path / "outside" / A
    outside.mkdir(parents=True)
    victim = outside / "manual.en.json"
    victim.write_text("keep me")
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache" / "transcripts").symlink_to(tmp_path / "outside", target_is_directory=True)
    run(capsys, "prune", "--all")
    assert victim.exists()


def test_invalid_values_rejected() -> None:
    with pytest.raises(SystemExit):
        cli.main(["cache", "prune", "--max-entries", "0"])


def _foreign(tmp_path: Path) -> tuple[Path, Path, Path]:
    base = tmp_path / "cache" / "transcripts"
    (base / "notes").mkdir(parents=True, exist_ok=True)
    doc = base / "notes" / "todo.md"
    doc.write_text("mine")
    loose = base / "readme.txt"
    loose.write_text("mine")
    inside = base / A / "notes.md"
    inside.parent.mkdir(parents=True, exist_ok=True)
    inside.write_text("mine")
    return doc, loose, inside


def test_foreign_entries_survive_prune_and_all(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    doc, loose, inside = _foreign(tmp_path)
    cached = seed(tmp_path, A, 40)
    keep = seed(tmp_path, B, 0)
    run(capsys, "prune", "--older-than", "1", "--max-mb", "1", "--max-entries", "1")
    assert not cached.exists()
    out = run(capsys, "prune", "--all")
    assert not keep.exists()
    assert doc.exists() and loose.exists() and inside.exists()
    assert out["videos_removed"] == 1  # only B; A still holds a foreign file
    assert inside.parent.exists()


def test_all_refused_when_nothing_is_cache_shaped(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    base = tmp_path / "cache" / "transcripts" / "Documents"
    base.mkdir(parents=True)
    (base / "a.md").write_text("mine")
    assert cli.main(["cache", "prune", "--all"]) == 2
    captured = capsys.readouterr()
    assert "Refusing --all" in captured.err and captured.out == ""
    assert (base / "a.md").exists()
