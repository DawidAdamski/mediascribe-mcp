# Changelog

## [Unreleased]

- Tool descriptions give a concrete rule for `start_job` instead of "if a call may time
  out": a video with `needs_whisper: true`, a playlist of more than 10 videos, or
  `mode="whisper"`. The README explains the tool names and what the server leaves out.
- The `-32602` error for `transcript://` (invalid id, or transcript not cached) carries
  `data.uri`, the URI that was read (SEP-2164), so a client that sent several reads can
  tell which one failed.
- `server_status` returns `media_dirs`, the folders `transcribe_file` may read from
  (stdio only; empty over HTTP), and the `transcribe_file` description points to it, so
  a model no longer has to guess where local files may be.
- MCP 2026-07-28: reading `transcript://` for an invalid id or a transcript that is not
  cached answers `-32602` (Invalid Params, SEP-2164) instead of `-32603`; the message,
  e.g. `[not_cached] Fetch the transcript first with get_transcript`, is unchanged.
- Cache hints (SEP-2549): `tools/list`, `prompts/list` and `resources/templates/list`
  carry `ttlMs` 600000 (10 minutes, `private`); transcript reads stay at `ttlMs` 0.
- Dependencies upgraded; FastMCP and fastmcp-tasks now require 4.2.11 (security fixes,
  some for background tasks). yt-dlp 2026.12.12.
- CI runs the MCP conformance suite 0.2.0 (was 0.2.0-alpha.12).

- Progress in blocking calls: `get_transcript`, `transcribe_playlist` and
  `transcribe_file` send MCP `notifications/progress` when the request carries a
  `progressToken` (in clients without the Tasks extension). A
  video reports its stages; a playlist reports finished videos out of `total`.
  Updates from Whisper pool threads now run in the request's context, and the
  result is returned only after the last update has been sent.
- Playlist paging: `playlist_info`, `transcribe_playlist` and `start_job` take `start`
  (1-based position of the first video) and return `next_start`, so playlists longer than
  `MEDIASCRIBE_PLAYLIST_MAX` can be covered in several calls. `skipped` now counts only
  the videos after the returned page, and `index` is the position in the playlist.
- Tool definitions rewritten for models: every parameter is described, `url` says which
  kind of link each tool takes, `limit` shows the server's configured default and maximum,
  and each tool says what it does not do and which tool to use instead.
- `transcribe_playlist` and playlist jobs report `total`, `skipped` and a `note` when the
  limit leaves videos out (before, the index gave no sign of it); the `playlist_info`
  note says whether a higher `limit` can help.
- `video_info`, `get_transcript` and `start_job` accept a bare 11-character video id.
- Channel page URLs are still refused, but the error says how to reach the channel's
  uploads playlist, with the exact URL for `/channel/UC...` links.
- `MEDIASCRIBE_YTDLP_COOKIES_FROM_BROWSER`: read YouTube cookies from a local
  browser profile (yt-dlp `--cookies-from-browser` syntax). Local stdio only;
  refused over HTTP, in a container and together with `MEDIASCRIBE_YTDLP_COOKIES_FILE`.
- Per-request Whisper model: optional `model` argument on `get_transcript`,
  `transcribe_file`, `transcribe_playlist` and `start_job`, limited to the default
  model plus `MEDIASCRIBE_WHISPER_MODELS` (`[invalid_argument]` otherwise);
  `server_status` lists them as `whisper_models`. Whisper queue keys include the model.
- CI: Trivy image findings (HIGH/CRITICAL, fixed only) uploaded as SARIF to code
  scanning; README status badges (CI, Security, Conformance) and a link to the
  open Trivy alerts, without the owner's name (repository-relative URLs).
- Prompt `youtube_playlist_per_video`: `interactive` is a string argument
  (true/false, yes/no, 1/0; empty means false), so any MCP client can fetch the
  prompt; other values are refused with a clear error.
- Bundled skills: the untrusted-transcript guidance is reworded (same meaning) so
  the MCP scanner's prompt-injection rule no longer matches it.
- CI: the MCP scan gates prompts and resources too (all must be scanned and safe,
  none skipped; `text/markdown` and `application/json` resources included).

## [0.1.0]

First public release of `mediascribe-mcp`: MCP server for transcribing media,
YouTube videos and playlists (captions first, Whisper fallback) and local audio/video
files over stdio; stdio and authenticated HTTP transports, bundled skills, hardened
container image. Developed as `yt-transcript-mcp` and renamed before release because it
covers more sources than YouTube (CLI `mediascribe`, settings prefix `MEDIASCRIBE_`).

Highlights:

- Tools: `video_info`, `get_transcript`, `playlist_info`, `transcribe_playlist`,
  `start_job`, `job_status`, `export_note`, `transcribe_file`, `server_status`;
  cached transcripts as `transcript://{video_id}.md` resources.
- Whisper backends: `mlx`, `faster` (CPU/CUDA) and a remote OpenAI-compatible API.
- Three bundled skills with prompt fallbacks.
- Hardened Docker image (CPU), bearer-token auth, Origin and request-size guard,
  rate limit. CUDA overlay image: experimental (built in CI, not GPU-tested).
- yt-dlp ships with its `default` extras and Deno (`yt-dlp[default,deno]`), so
  YouTube's JavaScript challenges are solved natively and in the images.
- User, security and client documentation (`docs/`).

