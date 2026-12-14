# Configuration

All settings are environment variables with the prefix `MEDIASCRIBE_`, read once at
start-up and validated; an invalid value (including a number out of range, or an
unusable cache folder) stops the server with a `Configuration error` and exit
code 2. Empty variables are ignored. Paths may start with `~`.
List values: `MEDIASCRIBE_ALLOWED_ORIGINS` and `MEDIASCRIBE_NOTE_DEFAULT_TAGS` are comma
separated, `MEDIASCRIBE_MEDIA_DIRS` uses the OS path separator (`:` on Linux/macOS).
The only command line option is `serve --transport stdio|http`, which overrides
`MEDIASCRIBE_TRANSPORT`.

## Server and HTTP

| Variable | Default | Description |
|----------|---------|-------------|
| `MEDIASCRIBE_TRANSPORT` | `stdio` | `stdio` or `http`. The container image sets `http`. |
| `MEDIASCRIBE_HOST` | `127.0.0.1` | Bind address for HTTP. The image sets `0.0.0.0` (publish the port on loopback only). |
| `MEDIASCRIBE_PORT` | `8000` | HTTP port (1-65535). The MCP endpoint is `/mcp`, the health check `/health`. |
| `MEDIASCRIBE_AUTH_TOKEN` | none | Bearer token, 32-256 printable ASCII characters without whitespace. Required for HTTP (this or the file). |
| `MEDIASCRIBE_AUTH_TOKEN_FILE` | none | File containing the token (preferred; Docker secret). Setting both is an error. |
| `MEDIASCRIBE_ALLOWED_ORIGINS` | empty | Extra browser origins accepted in the `Origin` header. Requests without `Origin` and `http://localhost`/`127.0.0.1` are always accepted. |
| `MEDIASCRIBE_IN_CONTAINER` | `false` | Set by the image; silences the "exposed without TLS" warning for a non-loopback bind. |
| `MEDIASCRIBE_LOG_LEVEL` | `info` | `debug`, `info`, `warning` or `error`. Logs go to stderr with tokens masked. |

## Notes

| Variable | Default | Description |
|----------|---------|-------------|
| `MEDIASCRIBE_NOTES_DIR` | none | Existing folder where `export_note` saves Markdown notes. Without it notes are returned, not saved. |
| `MEDIASCRIBE_NOTE_TEMPLATE` | none | Path to a Jinja2 template replacing the built-in note template. Must compile at start-up. |
| `MEDIASCRIBE_NOTE_DEFAULT_TAGS` | `youtube` | Tags used when the call gives none. |
| `MEDIASCRIBE_MEDIA_DIRS` | empty | Folders from which `transcribe_file` may read audio/video. Stdio only; ignored (with a warning) over HTTP. |

## Whisper

| Variable | Default | Description |
|----------|---------|-------------|
| `MEDIASCRIBE_WHISPER_BACKEND` | `auto` | `auto` (first installed of `mlx`, `faster`, else remote if configured), `mlx` (Apple Silicon, Metal), `faster` (CPU/CUDA), `remote`, or `off`. |
| `MEDIASCRIBE_WHISPER_MODEL` | `large-v3-turbo` | Default model name for the local backends. |
| `MEDIASCRIBE_WHISPER_MODELS` | empty | Comma-separated extra models a client may choose per request with the `model` argument of `get_transcript`, `transcribe_file`, `transcribe_playlist` and `start_job`. Allowed = the backend's default model (`MEDIASCRIBE_WHISPER_MODEL`, or `MEDIASCRIBE_WHISPER_REMOTE_MODEL` for the remote backend) plus this list; anything else gets `[invalid_argument]`, so clients can never make the server download an arbitrary Hugging Face repo. `server_status` lists them as `whisper_models` (default first). See [per-request models](#per-request-whisper-models). |
| `MEDIASCRIBE_WHISPER_DEVICE` | `auto` | `auto`, `cpu` or `cuda` (`faster` backend). |
| `MEDIASCRIBE_WHISPER_COMPUTE` | none | Compute type of `faster-whisper`. Default: `float16` on `cuda`, otherwise `int8`. |
| `MEDIASCRIBE_WHISPER_REMOTE_URL` | none | Base URL of an OpenAI-compatible transcription API. Must be `https` unless the host is loopback. |
| `MEDIASCRIBE_WHISPER_REMOTE_MODEL` | `whisper-1` | Model name sent to the remote API. |
| `MEDIASCRIBE_WHISPER_REMOTE_TOKEN` | none | Bearer token for the remote API (masked in logs). |
| `MEDIASCRIBE_WHISPER_TIMEOUT_MIN` | `120` | Upper bound for one Whisper run, in minutes (at least 1). |

### Per-request Whisper models

With `MEDIASCRIBE_WHISPER_MODELS=small,medium` a client may pass `model="small"`
to a tool that can run Whisper. Every listed model is downloaded on first use and
takes disk space and memory, so list only models the machine can run.

- **Cache.** Whisper results record their model in `source`
  (`whisper-faster/small`, `whisper-mlx/large-v3-turbo`, `whisper-remote/whisper-1`).
  A request with an explicit `model` is served from the cache only by a Whisper
  result of that model; a cached result of another model is transcribed again
  (and replaces it). Without `model`, any cached Whisper result is returned.
  Captions always win in `mode="auto"`, whatever the model.
- **Queue.** Concurrent requests for the same video, language and model share
  one run; different models run separately.
- **Remote backend.** The chosen name is sent as the remote API's `model` field.
  The default is `MEDIASCRIBE_WHISPER_REMOTE_MODEL`, so list the remote API's
  model names (not local ones) in `MEDIASCRIBE_WHISPER_MODELS` for a remote server.

## YouTube access and limits

| Variable | Default | Description |
|----------|---------|-------------|
| `MEDIASCRIBE_YTDLP_COOKIES_FILE` | none | Netscape cookies file for yt-dlp. Gives access to the account it came from: see [security](security.md). |
| `MEDIASCRIBE_YTDLP_COOKIES_FROM_BROWSER` | none | Read YouTube cookies straight from a local browser, in yt-dlp's `--cookies-from-browser` syntax `BROWSER[+KEYRING][:PROFILE][::CONTAINER]` (e.g. `firefox`, `chrome:Profile 1`); browsers: brave, chrome, chromium, edge, firefox, opera, safari, vivaldi, whale. Local stdio only: refused with `MEDIASCRIBE_TRANSPORT=http` or in a container, and together with `MEDIASCRIBE_YTDLP_COOKIES_FILE`. See [troubleshooting](troubleshooting.md) and [security](security.md). |
| `MEDIASCRIBE_MAX_DURATION_MIN` | `240` | Longest video (minutes) accepted for Whisper (at least 1). |
| `MEDIASCRIBE_PLAYLIST_LIMIT` | `25` | Default number of videos taken from a playlist when the call gives no `limit`. At least 1; must not exceed `MEDIASCRIBE_PLAYLIST_MAX`. |
| `MEDIASCRIBE_PLAYLIST_MAX` | `100` | Hard cap on videos per playlist call (at least 1). Longer playlists are read in pages: pass `next_start` from the result as `start`. |
| `MEDIASCRIBE_PLAYLIST_MAX_WHISPER_MIN` | `300` | Whisper time budget (minutes of video) for one playlist run with `mode` `auto` or `whisper`. `0` allows playlists only with `mode="captions"`. |
| `MEDIASCRIBE_MAX_CONCURRENT_JOBS` | `1` | Whisper runs at the same time (at least 1). Whisper runs queued or running are capped at `MEDIASCRIBE_MAX_ACTIVE_JOBS + 4 x value`; a new one beyond that gets `[busy]`. |
| `MEDIASCRIBE_MAX_ACTIVE_JOBS` | `10` | Playlist runs (`transcribe_playlist`, also as a background task) and `start_job` jobs at the same time (at least 1); more of these get `[busy]`. `get_transcript` calls and tasks are not counted here: they queue for a Whisper slot (see `MEDIASCRIBE_MAX_CONCURRENT_JOBS`). Also sizes the HTTP connection limit (`max(16, 4 x value)`). |
| `MEDIASCRIBE_RATE_LIMIT_PER_MIN` | `300` | Authenticated MCP requests per minute (HTTP, at least 1). |
| `MEDIASCRIBE_MAX_REQUEST_BYTES` | `1048576` | Largest HTTP request body; larger gets `413` (at least 1). |

## Cache

| Variable | Default | Description |
|----------|---------|-------------|
| `MEDIASCRIBE_CACHE_DIR` | user cache dir (the image: `/data/cache`) | Transcript cache and Whisper work files (`work/<pid>-<random>/`, one folder per server process). Several stdio servers on the same host (same pid namespace) may share it: at start-up a server removes only work folders whose process is gone or that were untouched for `MEDIASCRIBE_WHISPER_TIMEOUT_MIN` + 60 minutes. Do **not** share one cache dir between processes in different pid namespaces (host and container, two containers, NFS across hosts): the stale work-folder sweep judges liveness by pid and may delete the other side's in-flight download. Use separate cache dirs or volumes. |
| `MEDIASCRIBE_CACHE_MAX_MB` | `500` | Size cap of the cache (at least 1). |
| `MEDIASCRIBE_CACHE_TTL_DAYS` | `30` | Age after which cached transcripts expire (at least 1). |
| `MEDIASCRIBE_CACHE_MAX_ENTRIES` | `2000` | Most cached videos (one folder per video; at least 1). Beyond it the oldest videos are removed after the age limit, together with the size cap. |

All three limits run automatically at start-up and on every cache write. To
inspect or clean the cache by hand (also while a server runs; work folders are
never touched):

```bash
mediascribe cache stats      # JSON: entries, total_mb, oldest/newest age in days, cache_dir
mediascribe cache prune      # apply the configured limits now
mediascribe cache prune --older-than 7 --max-mb 100 --max-entries 500
mediascribe cache prune --all --dry-run   # report only; drop --dry-run to clear every transcript
```

`--older-than` (days), `--max-mb` and `--max-entries` default to the configured
values. The command prints a JSON summary of what was (or, with `--dry-run`,
would be) removed. It only deletes files inside the cache folder's
`transcripts/` tree and never follows symlinks out of it. Whisper models are not
part of this cache; see [troubleshooting](troubleshooting.md#cache-grows--disk-space).

## Docker Compose variables

`docker/compose.yaml` additionally reads `MEDIASCRIBE_HOST_PORT` (host port, default
`8000`) and `MEDIASCRIBE_SECRETS_DIR` (folder with the `auth_token` file, default
`./secrets` relative to the compose file). `HF_HOME` in the image points to the
`models` volume so Whisper models are downloaded once.
