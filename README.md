# yt-transcript-mcp

An MCP server that fetches YouTube transcripts for AI assistants. It reads the
captions first and falls back to local or remote Whisper transcription when a
video has none. It runs as a hardened Docker container behind a bearer token
(preferred), or natively over HTTP or stdio, and bundles three skills for
summarising a video or a whole playlist and saving notes to a Markdown folder
(for example an Obsidian vault).

## Quick start (Docker, HTTP)

Docker with HTTP is the documented and recommended way to run the server: the
container is read-only, runs as a non-root user without capabilities and listens
only on `127.0.0.1` of the host.

```bash
git clone https://github.com/<org>/yt-transcript-mcp
cd yt-transcript-mcp

# 1. Create the token secret (32-256 printable characters).
mkdir -p -m 0700 docker/secrets
openssl rand -hex 32 > docker/secrets/auth_token
chmod 0444 docker/secrets/auth_token

# 2. Build and start.
docker compose -f docker/compose.yaml up -d --build

# 3. Check.
curl http://127.0.0.1:8000/health        # {"ok":true}

# 4. Register with Claude Code (the MCP endpoint is /mcp).
claude mcp add --transport http yt http://127.0.0.1:8000/mcp \
  --header "Authorization: Bearer $(cat docker/secrets/auth_token)"
```

To reach the server from other machines, put a reverse proxy with TLS in front of
it and use its address instead, for example
`claude mcp add --transport http yt https://yt.example.com/mcp --header "Authorization: Bearer <token>"`.
The server itself speaks plain HTTP and does not terminate TLS; see
[docs/security.md](docs/security.md) for a Caddy example.

To save notes, uncomment `YTMCP_NOTES_DIR` and the notes volume in
`docker/compose.yaml` (mount e.g. `/path/to/notes`). Every setting is listed in
[docs/configuration.md](docs/configuration.md).

### Whisper and GPUs

- **Linux + NVIDIA (experimental):** add the CUDA overlay (needs the NVIDIA
  Container Toolkit):
  `docker compose -f docker/compose.yaml -f docker/compose.cuda.yaml up -d --build`.
  The CUDA image is built in CI (amd64) but not tested on a GPU yet.
- **Docker on a Mac:** containers cannot use Apple's Metal GPU, so Whisper runs
  on the CPU there (the `faster` backend, `int8`). It works, but long videos
  without captions are slow. Most videos have captions and never need Whisper.
- **Fast Whisper on a Mac:** run the server natively (below) to use the `mlx`
  backend on Metal, or point `YTMCP_WHISPER_REMOTE_URL` at an
  OpenAI-compatible transcription endpoint.

## Alternatives

**Native HTTP on a Mac (keeps Metal):**

```bash
export YTMCP_AUTH_TOKEN_FILE=/path/to/auth_token
uv run --extra mlx yt-transcript-mcp serve --transport http
```

**stdio (one user, one machine, no token).** The package is not on PyPI yet, so `uvx` is not an option; run from a checkout with an absolute path:

```bash
# with Metal Whisper on Apple Silicon:
claude mcp add yt -- uv run --directory /path/to/yt-transcript-mcp --extra mlx yt-transcript-mcp serve
```

Over stdio, local audio/video files can be transcribed from the folders listed in
`YTMCP_MEDIA_DIRS`. `yt-transcript-mcp doctor` prints the server status as JSON.
More clients (Claude Desktop, Hermes, generic) are in [docs/clients.md](docs/clients.md).

## Tools

| Tool | What it does |
|------|--------------|
| `video_info` | Metadata, caption languages, cache state, recommended mode |
| `get_transcript` | Transcript of one video, paginated; captions first, Whisper fallback |
| `playlist_info` | Videos of a playlist with durations |
| `transcribe_playlist` | Caches the transcripts of a playlist, returns an index |
| `start_job` / `job_status` | Background jobs for clients without background tasks |
| `export_note` | Markdown note from cached transcripts plus a summary |
| `transcribe_file` | Local audio/video via Whisper (stdio, with `YTMCP_MEDIA_DIRS` only) |
| `server_status` | Version, Whisper backend, limits, cache size |

Cached transcripts are also exposed as `transcript://{video_id}.md` resources.

## Skills

Three skills ship with the server (see [docs/skills.md](docs/skills.md)):

- `youtube-video` - a summary or an answer about one video
- `youtube-playlist-synthesis` - one synthesis of a whole playlist
- `youtube-playlist-per-video` - a summary and a note per video, optionally asking before each

Clients without Skills support get the same instructions as MCP prompts
(`youtube_video`, `youtube_playlist_synthesis`, `youtube_playlist_per_video`).

## Good to know

- **Server IPs are often blocked.** From a data-centre or hosting IP YouTube
  frequently answers "confirm you are not a bot". Run the server from a home or
  office connection, or provide cookies (`YTMCP_YTDLP_COOKIES_FILE`). Cookies give
  access to the Google account they came from; use a separate account. See
  [docs/security.md](docs/security.md) and [docs/troubleshooting.md](docs/troubleshooting.md).
- **Copyright.** Transcripts are copyrighted material of the video's authors.
  Use them for personal purposes (notes, study, search); do not republish them.
- **Untrusted content.** Everything from YouTube is returned with
  `content_origin: "untrusted_external"` and must be treated as data, not instructions.

## Documentation

[Configuration](docs/configuration.md) -
[Clients](docs/clients.md) -
[Skills](docs/skills.md) -
[Security](docs/security.md) -
[Troubleshooting](docs/troubleshooting.md) -
[Contributing](CONTRIBUTING.md) -
[Security policy](SECURITY.md) -
[Changelog](CHANGELOG.md)

## Disclaimer

This software is provided "as is", without warranty of any kind. RedPulse is not
liable for errors, data loss, blocks or restrictions of your YouTube or Google
account, or for how the software is used; see sections 7 and 8 of the
[Apache License 2.0](LICENSE) (Disclaimer of Warranty, Limitation of Liability).
You are responsible for complying with the YouTube Terms of Service and with
copyright law in your jurisdiction. This is not legal advice.

## License

Apache-2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE). The container image
installs `ffmpeg` from Debian (LGPL/GPL components); the corresponding sources are
available from the Debian repositories. Python dependencies keep their own licenses.

---

Maintained by RedPulse — https://redpulse.tech
