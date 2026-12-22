"""Caption parsing (json3, VTT), language choice, pagination and file-name slugs."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

CHUNK_CHARS = 45_000


@dataclass(frozen=True)
class Segment:
    start: float
    text: str


def parse_json3(raw: str) -> list[Segment]:
    data = json.loads(raw)
    out: list[Segment] = []
    for ev in data.get("events", []):
        segs = ev.get("segs")
        if not segs:
            continue
        text = "".join(s.get("utf8", "") for s in segs).strip()
        if not text or text == "\n":
            continue
        out.append(Segment(ev.get("tStartMs", 0) / 1000.0, text))
    return out


_VTT_TS = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[.,](\d{3})"
)


def parse_vtt(raw: str) -> list[Segment]:  # noqa: C901 - one pass over cue lines; each branch is a VTT case
    """Parse VTT, dropping the rolling duplicates typical for YouTube auto captions."""
    out: list[Segment] = []
    start: float | None = None
    buf: list[str] = []

    def flush() -> None:
        nonlocal start, buf
        if start is not None and buf:
            text = re.sub(r"<[^>]+>", "", " ".join(buf))
            text = re.sub(r"\s+", " ", text).strip()
            if text:
                out.append(Segment(start, text))
        start, buf = None, []

    for line in raw.splitlines():
        line = line.rstrip()
        m = _VTT_TS.search(line)
        if m:
            flush()
            h, mi, s, ms = (int(m.group(i)) for i in range(1, 5))
            start = h * 3600 + mi * 60 + s + ms / 1000.0
            continue
        if not line or line.startswith(("WEBVTT", "Kind:", "Language:", "NOTE", "STYLE")):
            continue
        if start is not None:
            buf.append(line)
    flush()

    deduped: list[Segment] = []
    for seg in out:
        if deduped:
            prev = deduped[-1].text
            cur = seg.text
            if cur == prev:
                continue
            if cur.startswith(prev) and len(prev) > 10:
                deduped[-1] = Segment(deduped[-1].start, cur)
                continue
            if prev.endswith(cur) and len(cur) > 10:
                continue
        deduped.append(seg)
    return deduped


def pick_lang(available: Mapping[str, Any], want: str, original: str | None) -> str | None:  # noqa: C901 - ordered fallback list of language matches
    """Choose a caption track key; never prefers an auto-translation over the original."""
    if not available:
        return None
    folded = {k.casefold(): k for k in reversed(list(available))}  # first key wins
    keys = list(available)

    if want != "auto":
        w = want.casefold()
        if w in folded:
            return folded[w]
        for k in keys:
            kf = k.casefold()
            if kf.startswith(w + "-") and not kf.endswith("-orig"):
                return k
        return None

    candidates: list[str] = []
    if original:
        candidates += [f"{original}-orig", original]
    candidates += ["en-orig", "en"]
    for c in candidates:
        if c.casefold() in folded:
            return folded[c.casefold()]
    for k in keys:
        if k.casefold().endswith("-orig"):
            return k
    return keys[0]


def fmt_ts(seconds: float) -> str:
    sec = max(0, int(seconds))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:d}:{s:02d}"


def to_plain(segs: Iterable[Segment]) -> str:
    return "\n".join(s.text for s in segs)


def to_timed(segs: Iterable[Segment]) -> str:
    return "\n".join(f"[{fmt_ts(s.start)}] {s.text}" for s in segs)


@dataclass
class Page:
    text: str
    offset: int
    next_offset: int | None
    total_chars: int
    has_more: bool


def paginate(text: str, offset: int, chunk: int = CHUNK_CHARS) -> Page:
    """Return one chunk of text, cut at a newline within the last 20% when possible."""
    if offset < 0:
        raise ValueError("offset must be >= 0")
    total = len(text)
    if offset >= total:
        return Page("", offset, None, total, False)
    end = min(offset + chunk, total)
    if end < total:
        cut = text.rfind("\n", offset + int(chunk * 0.8), end)
        if cut > offset:
            end = cut + 1
    more = end < total
    return Page(text[offset:end], offset, end if more else None, total, more)


_UNSAFE = re.compile(r"[\x00-\x1f\x7f]|[\\/:*?\"<>|#^\[\]]")


def slugify(text: str, max_bytes: int = 200) -> str:
    text = _UNSAFE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip(" .-_")
    text = text.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")
    text = text.rstrip(" .-_")
    return text or "untitled"
