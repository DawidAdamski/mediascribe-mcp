"""Render transcripts into Markdown notes and write them safely into a notes folder."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import date
from importlib import resources
from pathlib import Path

import jinja2

from .captions import fmt_ts, slugify
from .errors import PathNotAllowedError, UserFacingError
from .logging_setup import logger
from .store import Transcript
from .templating import make_environment

_MAX_NAME_BYTES = 255
_MAX_DUPLICATES = 100
_CONTROL = re.compile(r"[\x00-\x1f\x7f  ]+")
_DATAVIEW_FENCE = re.compile(
    r"^((?:[ \t]*(?:>|[-*+]|\d+[.)]))*[ \t]*(?:`{3,}|~{3,})[ \t]*)dataview(?:js)?\b",
    re.I | re.M,
)
_MD_SPECIAL = re.compile(r"([\[\]()!])")


@dataclass
class Note:
    filename: str
    content: str
    transcript_uris: list[str]


def neutralize(text: str, *, strict: bool) -> str:
    """Defuse constructs that Obsidian plugins would execute.

    strict (transcripts): no backticks, templater tags or tilde fences survive.
    non-strict (summary): only dataview(js) blocks and inline queries are defused.
    """
    if strict:
        text = text.replace("\\", "\\\\")
        return text.replace("`", "\\`").replace("<%", "<\\%").replace("~~~", "\\~\\~\\~")
    text = _DATAVIEW_FENCE.sub(lambda m: m.group(1) + "text", text)
    return text.replace("`$=", "`\\$=").replace("<%", "<\\%")


def _scalar(value: str | None) -> str | None:
    if value is None:
        return None
    return _CONTROL.sub(" ", value).replace("<%", "<\\%").strip()


def _md_inline(text: str) -> str:
    """Escape a one-line scalar for use in Markdown body text and link labels."""
    return _MD_SPECIAL.sub(r"\\\1", neutralize(text, strict=True))


def load_template(path: Path | None) -> jinja2.Template:
    try:
        if path is None:
            source = (
                resources.files("yt_transcript_mcp")
                .joinpath("templates/default.md.j2")
                .read_text(encoding="utf-8")
            )
        else:
            source = path.read_text(encoding="utf-8")
        return make_environment().from_string(source)
    except Exception as exc:
        logger.error("note template could not be loaded: %s", type(exc).__name__)
        raise UserFacingError("Note template could not be loaded") from None


def render_note(
    transcripts: list[Transcript],
    *,
    summary: str,
    title: str | None,
    tags: list[str],
    include_transcript: bool,
    timestamps: bool,
    template: jinja2.Template,
    today: date,
) -> Note:
    if not transcripts:
        raise UserFacingError("no transcripts to put in the note")
    if title is None or not title.strip():
        if len(transcripts) != 1:
            raise UserFacingError("title is required for multi-video notes")
        title = transcripts[0].title
    clean_title = _scalar(title) or "untitled"

    videos = [
        {
            "url": t.url,
            "title": _scalar(t.title) or t.video_id,
            "title_md": _md_inline(_scalar(t.title) or t.video_id),
            "channel": _scalar(t.channel),
            "channel_md": _md_inline(_scalar(t.channel) or ""),
            "published": t.published,
            "duration": fmt_ts(t.duration_s) if t.duration_s is not None else None,
            "language": t.language,
            "transcription": t.source,
        }
        for t in transcripts
    ]
    texts = [
        neutralize(t.timed_text if timestamps else t.plain_text, strict=True) for t in transcripts
    ]
    try:
        content = template.render(
            title=clean_title,
            title_md=_md_inline(clean_title),
            videos=videos,
            created=today.isoformat(),
            tags=[c for c in (_scalar(tag) for tag in tags) if c],
            summary=neutralize(summary, strict=False),
            include_transcript=include_transcript,
            transcripts=texts if include_transcript else [],
        )
    except Exception as exc:
        logger.error("note template failed to render: %s", type(exc).__name__)
        raise UserFacingError("Note template failed to render") from None

    uris = [] if include_transcript else [f"transcript://{t.video_id}.md" for t in transcripts]
    return Note(
        filename=f"{today:%Y-%m-%d} {slugify(clean_title)}.md",
        content=content,
        transcript_uris=uris,
    )


def _fit(stem: str, suffix: str, ext: str) -> str:
    """Trim stem so that stem + suffix + ext fits in 255 bytes."""
    budget = _MAX_NAME_BYTES - len((suffix + ext).encode())
    stem = stem.encode()[:budget].decode("utf-8", errors="ignore")
    stem = stem.rstrip(" .")
    return stem + suffix + ext


def write_note(note: Note, notes_dir: Path) -> Path:
    base = notes_dir.resolve()
    raw = Path(note.filename)
    if raw.name != note.filename or note.filename in ("", ".", ".."):
        raise PathNotAllowedError("note path is outside the notes folder")
    ext = raw.suffix
    stem = raw.name[: len(raw.name) - len(ext)] if ext else raw.name
    for n in range(1, _MAX_DUPLICATES + 1):
        name = _fit(stem, "" if n == 1 else f" ({n})", ext)
        target = (base / name).resolve()
        if target.parent != base or target.name != name:
            raise PathNotAllowedError("note path is outside the notes folder")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(target, flags, 0o644)
        except FileExistsError:
            continue
        except OSError:
            raise PathNotAllowedError("note could not be written to the notes folder") from None
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(note.content)
        except OSError:
            target.unlink(missing_ok=True)
            raise UserFacingError("note could not be written to the notes folder") from None
        return target
    raise UserFacingError("too many notes with the same name")
