# Troubleshooting

Start with `server_status` (or `yt-transcript-mcp doctor`): it shows the version,
`ffmpeg`, `yt_dlp_version`, the Whisper backend, `whisper_warning`, whether
cookies are set and the active limits.

## ffmpeg is missing

`ffmpeg: false` in the status. The Docker image includes it. For a native run
install it (`brew install ffmpeg`, `apt install ffmpeg`). Whisper needs it to
decode audio; `ffprobe` (part of ffmpeg) enforces the duration limit for local
files.

## YouTube changed and downloads fail

yt-dlp needs frequent updates. The image installs dependencies from `uv.lock`
and compose uses the locally built tag, so `build --pull` does not update
yt-dlp. Run `uv lock --upgrade-package yt-dlp` (or pull a release that bumps it),
then `docker compose -f docker/compose.yaml build` and
`docker compose -f docker/compose.yaml up -d`. Once published images exist,
`docker compose pull` fetches a release. Native: `uv lock --upgrade-package
yt-dlp && uv sync`. Check `yt_dlp_version` in the status.

## No Whisper backend

`server_status.whisper_warning` reads "No Whisper backend: videos without
captions cannot be transcribed". Captions still work. Install an engine
(`--extra mlx` on Apple Silicon, `--extra faster` elsewhere; the Docker image
has `faster`) or set `YTMCP_WHISPER_REMOTE_URL`. An explicit
`YTMCP_WHISPER_BACKEND=mlx` or `faster` without the package stops the server at
start-up. Remember that Docker on a Mac uses the CPU.

## Transcripts are cut off (pagination)

Long transcripts come in pages. When `has_more` is true, call again with
`offset=next_offset`. The same goes for `job_status` of a transcript job.

## HTTP errors

- `401` - missing or wrong bearer token. Check the `Authorization: Bearer ...`
  header and that the token matches the secret the server started with.
- `403` - the `Origin` header is not allowed. Add the origin to
  `YTMCP_ALLOWED_ORIGINS` (browser-based clients only).
- `413` - request body larger than `YTMCP_MAX_REQUEST_BYTES`.
- A rate-limit error from the MCP layer - more than `YTMCP_RATE_LIMIT_PER_MIN`
  authenticated requests in a minute.
- `503` - too many simultaneous connections.

## "YouTube asks to confirm you are not a bot"

YouTube blocks many data-centre and VPN addresses. Run the server from a
residential connection, or export cookies of a **separate** Google account in
Netscape format, mount the file as a secret and set `YTMCP_YTDLP_COOKIES_FILE`
(see the commented lines in `docker/compose.yaml`). Read the cookie warning in
[security.md](security.md) first. Age-restricted, members-only and private videos
need cookies of an account that may watch them.

## `[busy]` errors

`YTMCP_MAX_ACTIVE_JOBS` background jobs are already running. Wait for one to
finish or raise the limit.

## `[limit_exceeded]` "Playlist may need up to N min ..."

The Whisper time budget of a playlist run (`YTMCP_PLAYLIST_MAX_WHISPER_MIN`)
would be exceeded. Use `mode="captions"`, a smaller `limit`, or raise the budget.

## Notes are not saved

`notes_enabled: false` means `YTMCP_NOTES_DIR` is unset. In Docker the mounted
host folder must be writable by UID 10001. Fetch the transcripts with
`get_transcript` before calling `export_note`.
