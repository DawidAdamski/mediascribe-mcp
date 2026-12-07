import pytest

from yt_transcript_mcp.errors import InvalidUrlError
from yt_transcript_mcp.urls import VIDEO_ID_PATTERN, VIDEO_ID_RE, parse_youtube_url, video_ref

ID = "dQw4w9WgXcQ"
CANON = f"https://www.youtube.com/watch?v={ID}"
PL = "PLabcdefghij123"


@pytest.mark.parametrize(
    "url",
    [
        f"https://www.youtube.com/watch?v={ID}",
        f"youtu.be/{ID}?si=abc",
        f"https://youtu.be/{ID}?si=abc",
        f"https://m.youtube.com/watch?v={ID}&t=42",
        f"https://www.youtube.com/shorts/{ID}",
        f"https://www.youtube.com/live/{ID}",
        f"https://www.youtube.com/embed/{ID}",
        f"https://www.youtube-nocookie.com/embed/{ID}",
        f"https://music.youtube.com/watch?v={ID}",
        f"  https://WWW.YouTube.com./watch?v={ID}  ",
    ],
)
def test_valid_video(url):
    ref = parse_youtube_url(url)
    assert ref.kind == "video"
    assert ref.video_id == ID
    assert ref.canonical_url == CANON


def test_valid_playlist():
    ref = parse_youtube_url(f"https://www.youtube.com/playlist?list={PL}")
    assert ref.kind == "playlist"
    assert ref.canonical_url == f"https://www.youtube.com/playlist?list={PL}"


def test_video_with_list():
    ref = parse_youtube_url(f"{CANON}&list={PL}")
    assert ref.kind == "video"
    assert ref.playlist_url is not None
    assert ref.playlist_url.endswith(f"list={PL}")


@pytest.mark.parametrize("suffix", ["&list=WL&index=3", "&list=LL", f"&list=RD{ID}"])
def test_watch_with_private_or_mix_list(suffix):
    ref = parse_youtube_url(CANON + suffix)
    assert ref.kind == "video"
    assert ref.playlist_id is None
    assert ref.playlist_url is None


@pytest.mark.parametrize("lid", ["WL", "LL"])
def test_private_playlist_rejected(lid):
    with pytest.raises(InvalidUrlError, match="private"):
        parse_youtube_url(f"https://www.youtube.com/playlist?list={lid}")


@pytest.mark.parametrize(
    "url",
    [
        f"http://www.youtube.com/watch?v={ID}",
        f"https://youtube.com.evil.com/watch?v={ID}",
        "https://evil.com/?u=youtube.com",
        f"https://user@www.youtube.com/watch?v={ID}",
        f"https://www.youtube.com:8443/watch?v={ID}",
        "file:///etc/passwd",
        "https://169.254.169.254/latest",
        "https://www.youtube.com/watch?v=short",
        "ytsearch:python",
        "https://www.youtube.com:99999/x",
        "https://[::1/x",
        "https://www.youtube.com/@channel",
        "https://www.youtube.com/channel/UCabc",
        "https://www.youtube.com/playlist?list=RDxyz1234567",
        "",
        "   ",
    ],
)
def test_rejected(url):
    with pytest.raises(InvalidUrlError):
        parse_youtube_url(url)


def test_error_truncates_echoed_input():
    with pytest.raises(InvalidUrlError) as ei:
        parse_youtube_url("https://evil.com/" + "a" * 5000)
    assert len(ei.value.message) < 300


def test_video_ref():
    assert video_ref(ID).canonical_url == CANON
    with pytest.raises(InvalidUrlError):
        video_ref("../etc/pass")
    with pytest.raises(InvalidUrlError):
        video_ref(ID + "\n")


def test_video_id_pattern_exported():
    assert VIDEO_ID_RE.pattern == f"^{VIDEO_ID_PATTERN}$"
