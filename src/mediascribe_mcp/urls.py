"""Strict YouTube URL parsing; anything outside the allow-list is rejected."""

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qs, urlsplit

from mediascribe_mcp.errors import InvalidUrlError

VIDEO_ID_PATTERN = r"[A-Za-z0-9_-]{11}"
VIDEO_ID_RE = re.compile(rf"^{VIDEO_ID_PATTERN}$")
_PLAYLIST_ID_RE = re.compile(r"^(PL|OL|UU|FL)[A-Za-z0-9_-]{10,62}$")
_CHANNEL_PATH_RE = re.compile(r"^/(?:@[^/]+|(?:channel|c|user)/([^/]+))(?:/|$)")
_CHANNEL_ID_RE = re.compile(r"^UC([A-Za-z0-9_-]{22})$")
_PATH_ID_RE = re.compile(r"^/(shorts|live|embed)/([^/]+)/?$")

_HOSTS = frozenset(
    {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtu.be",
        "youtube-nocookie.com",
        "www.youtube-nocookie.com",
    }
)
_ECHO_LIMIT = 100


def _short(raw: str) -> str:
    return raw if len(raw) <= _ECHO_LIMIT else raw[:_ECHO_LIMIT] + "..."


@dataclass(frozen=True)
class YouTubeRef:
    kind: Literal["video", "playlist"]
    video_id: str | None
    playlist_id: str | None

    @property
    def canonical_url(self) -> str:
        if self.kind == "video":
            return f"https://www.youtube.com/watch?v={self.video_id}"
        return f"https://www.youtube.com/playlist?list={self.playlist_id}"

    @property
    def playlist_url(self) -> str | None:
        if self.playlist_id is None:
            return None
        return f"https://www.youtube.com/playlist?list={self.playlist_id}"


def video_ref(video_id: str) -> YouTubeRef:
    if not VIDEO_ID_RE.fullmatch(video_id):
        raise InvalidUrlError(f"Invalid YouTube video id: {_short(video_id)!r}")
    return YouTubeRef("video", video_id, None)


def _video(video_id: str | None, list_id: str | None, raw: str) -> YouTubeRef:
    if video_id is None or not VIDEO_ID_RE.fullmatch(video_id):
        raise InvalidUrlError(f"Invalid YouTube video id in URL: {_short(raw)!r}")
    playlist = list_id if list_id and _PLAYLIST_ID_RE.fullmatch(list_id) else None
    return YouTubeRef("video", video_id, playlist)


def _channel_error(name: str | None) -> InvalidUrlError:
    """A channel page is refused, but the message says how to get its videos."""
    m = _CHANNEL_ID_RE.fullmatch(name or "")
    if m:
        return InvalidUrlError(
            "Channel pages are not supported. All uploads of this channel are the playlist "
            f"https://www.youtube.com/playlist?list=UU{m.group(1)}"
        )
    return InvalidUrlError(
        "Channel pages are not supported; use a video or playlist URL. All uploads of a "
        "channel are a playlist too: playlist?list=UU... (the channel id with UC changed to UU)"
    )


def parse_youtube_url(raw: str) -> YouTubeRef:  # noqa: C901 - one branch per accepted YouTube URL shape
    text = raw.strip()
    if not text:
        raise InvalidUrlError("Empty URL")
    if "://" not in text and not text.lower().startswith(("ytsearch", "file:")):
        text = "https://" + text
    try:
        parts = urlsplit(text)
        port = parts.port
        host = (parts.hostname or "").lower().rstrip(".")
        query = parse_qs(parts.query)
    except ValueError:
        raise InvalidUrlError(f"Malformed URL: {_short(raw)!r}") from None

    if parts.scheme.lower() != "https":
        raise InvalidUrlError(f"Only https YouTube URLs are accepted: {_short(raw)!r}")
    if parts.username is not None or parts.password is not None or port not in (None, 443):
        raise InvalidUrlError("URLs with credentials or a custom port are not accepted")
    if host not in _HOSTS:
        raise InvalidUrlError(f"Not a YouTube URL: {_short(raw)!r}")

    v = query.get("v", [None])[0]
    list_id = query.get("list", [None])[0]
    path = parts.path

    if host == "youtu.be":
        return _video(path.strip("/").split("/")[0] or None, list_id, raw)
    if path == "/watch":
        return _video(v, list_id, raw)
    if m := _PATH_ID_RE.match(path):
        return _video(m.group(2), list_id, raw)
    if path == "/playlist":
        if list_id in ("WL", "LL"):
            raise InvalidUrlError("This is a private list — open a single video instead")
        if list_id is None or not _PLAYLIST_ID_RE.fullmatch(list_id):
            raise InvalidUrlError(f"Unsupported playlist id in URL: {_short(raw)!r}")
        return YouTubeRef("playlist", None, list_id)
    if m := _CHANNEL_PATH_RE.match(path):
        raise _channel_error(m.group(1))
    raise InvalidUrlError(f"Unsupported YouTube URL: {_short(raw)!r}")
