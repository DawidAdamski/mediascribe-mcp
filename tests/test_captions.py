"""Caption parser tests.

Fixtures: manual.json3 -> 3 segments (empty and "\\n" events dropped);
auto_rolling.vtt -> 3 segments (6 blocks with rolling repeats and inline tags).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from yt_transcript_mcp.captions import (
    Segment,
    fmt_ts,
    paginate,
    parse_json3,
    parse_vtt,
    pick_lang,
    slugify,
    to_plain,
    to_timed,
)

FIX = Path(__file__).parent / "fixtures" / "captions"


def test_json3_basic() -> None:
    segs = parse_json3((FIX / "manual.json3").read_text())
    assert len(segs) == 3
    assert segs[0].start == 0.0
    assert segs[1].text == "First, we plant tomatoes."
    assert segs[2].start == 65.5


def test_vtt_dedupes_rolling() -> None:
    segs = parse_vtt((FIX / "auto_rolling.vtt").read_text())
    assert len(segs) == 3
    assert all(a.text != b.text for a, b in zip(segs, segs[1:], strict=False))
    assert segs[0].text == "Welcome to the garden tour today"


def test_vtt_strips_tags() -> None:
    for seg in parse_vtt((FIX / "auto_rolling.vtt").read_text()):
        assert "<" not in seg.text and ">" not in seg.text


def test_pick_lang() -> None:
    assert pick_lang({"en": 1, "pl": 1}, "pl", None) == "pl"
    assert pick_lang({"en-US": 1}, "en", None) == "en-US"
    assert pick_lang({"en-orig": 1, "en": 1, "pl": 1}, "auto", "en") == "en-orig"
    assert pick_lang({"de": 1, "en": 1}, "auto", "de") == "de"
    assert pick_lang({"fr": 1}, "auto", None) == "fr"
    assert pick_lang({}, "pl", None) is None


def test_pick_lang_casefold_returns_original_key() -> None:
    assert pick_lang({"en-US": 1}, "en-us", None) == "en-US"
    assert pick_lang({"EN-orig": 1, "en": 1}, "auto", "En") == "EN-orig"


def test_pick_lang_none_original_never_matches_literal() -> None:
    assert pick_lang({"None-orig": 1, "None": 1, "en": 1}, "auto", None) == "en"


def test_pick_lang_auto_fallbacks() -> None:
    assert pick_lang({"fr": 1, "ja-orig": 1}, "auto", None) == "ja-orig"
    assert pick_lang({"fr": 1, "en": 1}, "auto", None) == "en"
    assert pick_lang({"pl": 1}, "en", None) is None


def test_fmt_ts() -> None:
    assert fmt_ts(59) == "0:59"
    assert fmt_ts(3661) == "1:01:01"
    assert fmt_ts(-5) == "0:00"


def test_plain_and_timed() -> None:
    segs = [Segment(0.0, "Hello"), Segment(61.0, "World")]
    assert to_plain(segs) == "Hello\nWorld"
    assert to_timed(segs) == "[0:00] Hello\n[1:01] World"


def test_paginate() -> None:
    t = ("x" * 99 + "\n") * 1000
    p = paginate(t, 0)
    assert p.next_offset is not None and p.next_offset <= 45_000
    assert t[p.next_offset - 1] == "\n"
    assert p.has_more and p.total_chars == len(t)
    end = paginate(t, len(t))
    assert end.has_more is False and end.text == "" and end.next_offset is None
    with pytest.raises(ValueError):
        paginate(t, -1)


def test_paginate_walks_whole_text() -> None:
    t = ("y" * 99 + "\n") * 1000
    out, off = [], 0
    while True:
        p = paginate(t, off)
        out.append(p.text)
        if p.next_offset is None:
            break
        off = p.next_offset
    assert "".join(out) == t


def test_slugify() -> None:
    assert slugify('a/b:c*?"<>|#^[]') == "abc"
    assert slugify("../../etc/passwd") == "etcpasswd"
    assert slugify("   ") == "untitled"
    assert slugify("a\x00b") == "ab"
    assert len(slugify("😀" * 300).encode()) <= 200
    assert slugify("Zażółć") == "Zażółć"
    assert len(slugify("ż" * 300, max_bytes=51).encode()) <= 51
