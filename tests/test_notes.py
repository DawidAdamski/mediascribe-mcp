from datetime import date
from pathlib import Path

import pytest
import yaml

from yt_transcript_mcp.errors import PathNotAllowedError, UserFacingError
from yt_transcript_mcp.notes import Note, load_template, render_note, write_note
from yt_transcript_mcp.store import Transcript

TODAY = date(2026, 12, 7)


def tr(vid: str = "abcdefghijk", title: str = "Title", text: str = "hello") -> Transcript:
    return Transcript(
        video_id=vid,
        url=f"https://www.youtube.com/watch?v={vid}",
        title=title,
        channel="Kanał X",
        published="2026-01-02",
        duration_s=125,
        language="pl",
        source="manual",
        plain_text=text,
        timed_text=f"[0:01] {text}",
        created="2026-12-07T00:00:00Z",
    )


def render(ts=None, **kw):
    args = dict(
        summary="sum",
        title=None,
        tags=["youtube"],
        include_transcript=True,
        timestamps=False,
        template=load_template(None),
        today=TODAY,
    )
    args.update(kw)
    return render_note(ts or [tr()], **args)


def frontmatter(content: str) -> dict:
    return yaml.safe_load(content.split("---\n")[1])


def test_frontmatter_valid_yaml():
    t = 'He said "hi": a\\b #x'
    fm = frontmatter(render([tr(title=t)], title=t).content)
    assert fm["title"] == t
    assert fm["channel"] == "Kanał X"
    assert fm["tags"] == ["youtube"]


def test_tag_injection():
    fm = frontmatter(render(tags=["a\nevil: 1"]).content)
    assert "evil" not in fm
    assert len(fm["tags"]) == 1


def test_title_newline_injection():
    fm = frontmatter(render(title="x\nevil: 1").content)
    assert "evil" not in fm


def test_write_stays_in_dir(tmp_path: Path):
    for bad in ("../x.md", "a/b.md", "/etc/x.md", ".."):
        with pytest.raises(PathNotAllowedError):
            write_note(Note(filename=bad, content="x", transcript_uris=[]), tmp_path)
    assert not (tmp_path.parent / "x.md").exists()


def test_symlink_target_refused(tmp_path: Path):
    outside = tmp_path / "outside.md"
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "n.md").symlink_to(outside)
    with pytest.raises(PathNotAllowedError):
        write_note(Note(filename="n.md", content="x", transcript_uris=[]), notes)
    assert not outside.exists()


def test_duplicate_suffix(tmp_path: Path):
    n = render()
    p1 = write_note(n, tmp_path)
    p2 = write_note(n, tmp_path)
    assert p2.name == p1.name[:-3] + " (2).md"
    assert p1.read_text(encoding="utf-8") == n.content


def test_emoji_long_title(tmp_path: Path):
    n = render(title="🎬" * 300)
    p1 = write_note(n, tmp_path)
    p2 = write_note(n, tmp_path)
    assert len(p1.name.encode()) <= 255 and len(p2.name.encode()) <= 255
    assert p2.exists() and p1 != p2


def test_long_name_duplicate_fits(tmp_path: Path):
    n = Note(filename="a" * 252 + ".md", content="x", transcript_uris=[])
    p1 = write_note(n, tmp_path)
    p2 = write_note(n, tmp_path)
    assert len(p2.name.encode()) <= 255 and p1 != p2


def test_weird_title_chars(tmp_path: Path):
    n = render(title="a/b:c\x00d " + "x" * 300)
    p = write_note(n, tmp_path)
    assert p.parent == tmp_path.resolve()
    assert "/" not in p.name


def test_multi_video_requires_title():
    with pytest.raises(UserFacingError, match="title is required"):
        render([tr("abcdefghijk"), tr("bcdefghijkl")])
    fm = frontmatter(render([tr("abcdefghijk"), tr("bcdefghijkl")], title="T").content)
    assert len(fm["source"]) == 2


def test_custom_template(tmp_path: Path):
    f = tmp_path / "t.j2"
    f.write_text("kanal: {{ videos[0].channel | yaml_str }}", encoding="utf-8")
    assert render(template=load_template(f)).content == 'kanal: "Kanał X"'


def test_template_errors_are_generic(tmp_path: Path):
    f = tmp_path / "t.j2"
    f.write_text("{{ ''.__class__.__mro__ }}{{ undefined_fn() }}", encoding="utf-8")
    with pytest.raises(UserFacingError) as ei:
        render(template=load_template(f))
    assert str(tmp_path) not in ei.value.message and "mro" not in ei.value.message


def test_neutralize_transcript():
    n = render([tr(text="```dataviewjs\nalert(1)\n```\n~~~ <% tp %>")])
    assert "```" not in n.content.split("## Transcript")[1]
    assert "~~~" not in n.content and "<%" not in n.content


def test_neutralize_summary():
    s = "```dataviewjs\nalert(1)\n```\n```python\nx=1\n```\n`$=1` <% a %>"
    c = render(summary=s).content
    assert "```text\nalert(1)" in c
    assert "```python" in c
    assert "dataviewjs" not in c
    assert "`$=" not in c and "<%" not in c


def test_without_transcript_returns_uris():
    n = render(include_transcript=False)
    assert n.transcript_uris == ["transcript://abcdefghijk.md"]
    assert "## Transcript" not in n.content


def test_timestamps_flag():
    assert "[0:01] hello" in render(timestamps=True).content


def test_backslash_before_backtick_is_defused():
    c = render([tr(text="\\`$=dv.x()\\`")]).content
    body = c.split("## Transcript")[1]
    assert "\\\\\\`" in body  # backslash escaped, then backtick escaped


def test_title_and_channel_neutralized_in_body():
    t = tr(title="`$=dv.x()` [a](http://e) ![[embed]]")
    t.channel = "`$=1`"
    c = render([t]).content
    body = c.split("---\n", 2)[2]
    assert "`" not in body.replace("\\`", "")
    for bad in ("[a](", "![[", "[[embed"):
        assert bad not in body
    assert frontmatter(c)["title"] == t.title


def test_dataview_in_blockquote_and_list():
    s = "> ```dataviewjs\n> x\n> ```\n- ```dataview\n  y\n1. ~~~DataviewJS\n"
    c = render(summary=s).content
    assert "dataview" not in c.lower()


def test_empty_tags_dropped():
    assert frontmatter(render(tags=["", " ", "a"]).content)["tags"] == ["a"]
