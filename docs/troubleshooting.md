# Troubleshooting

Start with `server_status` (or `mediascribe doctor`): it shows the version,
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

## yt-dlp warns about a missing JavaScript runtime

YouTube hides some audio and video formats behind JavaScript challenges, and
yt-dlp needs a JavaScript runtime (Deno) to solve them. Without one it logs
"No supported JavaScript runtime could be found ... some formats may be
missing" (visible with `MEDIASCRIBE_LOG_LEVEL=debug`) and Whisper downloads can fail
or get a worse format. The project depends on `yt-dlp[default,deno]`, which
installs a Deno binary next to the Python interpreter (`.venv/bin/deno`) and
the challenge solver (`yt-dlp-ejs`); the Docker images get both from `uv.lock`.
For a native run from a checkout, `uv sync` is enough. Check with `.venv/bin/deno --version` (or `deno --version` if you
installed Deno system-wide, which yt-dlp also finds on `PATH`). Other runtimes
(Node, Bun) are not enabled: Deno runs the solver without file or network
permissions.

## No Whisper backend

`server_status.whisper_warning` reads "No Whisper backend: videos without
captions cannot be transcribed". Captions still work. Install an engine
(`--extra mlx` on Apple Silicon, `--extra faster` elsewhere; the Docker image
has `faster`) or set `MEDIASCRIBE_WHISPER_REMOTE_URL`. An explicit
`MEDIASCRIBE_WHISPER_BACKEND=mlx` or `faster` without the package stops the server at
start-up. Remember that Docker on a Mac uses the CPU.

## GPU not visible in the container

The CUDA image needs the NVIDIA Container Toolkit on the host.

- Fedora/RHEL: the package is not in the distribution repositories. Add NVIDIA's
  repository first:
  `curl -fsSL https://nvidia.github.io/libnvidia-container/stable/rpm/nvidia-container-toolkit.repo | sudo tee /etc/yum.repos.d/nvidia-container-toolkit.repo`,
  then `sudo dnf install nvidia-container-toolkit`.
- Podman: generate the CDI spec (`sudo nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml`)
  and start the container with `--device nvidia.com/gpu=all`.
- SELinux in enforcing mode blocks `/dev/nvidia*` ("Permission denied"). Add
  `--security-opt=label=disable` (or `security_opt: ["label=disable"]` in compose).
  This turns off SELinux labelling for that one container only.
- Check: `podman run --rm --device nvidia.com/gpu=all --security-opt=label=disable docker.io/library/busybox ls /dev/nvidia0`.

## Transcripts are cut off (pagination)

Long transcripts come in pages. When `has_more` is true, call again with
`offset=next_offset`. The same goes for `job_status` of a transcript job.

## HTTP errors

- `401` - missing or wrong bearer token. Check the `Authorization: Bearer ...`
  header and that the token matches the secret the server started with.
- `403` - the `Origin` header is not allowed. Add the origin to
  `MEDIASCRIBE_ALLOWED_ORIGINS` (browser-based clients only).
- `413` - request body larger than `MEDIASCRIBE_MAX_REQUEST_BYTES`.
- A rate-limit error from the MCP layer - more than `MEDIASCRIBE_RATE_LIMIT_PER_MIN`
  authenticated requests in a minute.
- `503` - too many simultaneous connections.

## "YouTube asks to confirm you are not a bot"

YouTube blocks many data-centre and VPN addresses, and rate-limits (HTTP 429)
or bot-checks addresses that make many requests. Such blocks usually clear by
themselves within a few hours, so waiting is often enough. Otherwise give yt-dlp
the cookies of a logged-in account, in one of two ways (read the cookie warning in
[security.md](security.md) first; use a **separate** Google account, never your
main one):

- **Cookies file (any setup, also Docker/HTTP).** Export the cookies of the account
  in Netscape format, mount the file as a secret and set
  `MEDIASCRIBE_YTDLP_COOKIES_FILE` (see the commented lines in `docker/compose.yaml`).
- **From the browser (local stdio only).** Log in to YouTube with the separate
  account in a browser profile on the same machine and set
  `MEDIASCRIBE_YTDLP_COOKIES_FROM_BROWSER`, for example `chrome:Profile 2` or
  `firefox`. yt-dlp reads the cookies on each request, so they stay fresh. On
  macOS the first use of a Chromium-based browser (Chrome, Brave, Edge, ...) shows
  a Keychain prompt asking to let the server's Python read "Chrome Safe Storage":
  allow it (or "Always Allow") so the cookies can be decrypted; Safari may need
  Full Disk Access for the terminal or client that starts the server. The setting
  is refused over HTTP and in a container, by design.

Age-restricted, members-only and private videos need cookies of an account that
may watch them.

## `[busy]` errors

Either `MEDIASCRIBE_MAX_ACTIVE_JOBS` playlist runs or `start_job` jobs are already
running, or the Whisper queue is full (`MEDIASCRIBE_MAX_ACTIVE_JOBS + 4 x
MEDIASCRIBE_MAX_CONCURRENT_JOBS` runs queued or running). Wait for one to finish or
raise the limits. Videos with captions never wait for the Whisper queue.

## `[limit_exceeded]` "Playlist may need up to N min ..."

The Whisper time budget of a playlist run (`MEDIASCRIBE_PLAYLIST_MAX_WHISPER_MIN`)
would be exceeded. Use `mode="captions"`, a smaller `limit`, or raise the budget.

## Cache grows / disk space

The transcript cache is bounded by `MEDIASCRIBE_CACHE_TTL_DAYS` (30), `MEDIASCRIBE_CACHE_MAX_MB`
(500) and `MEDIASCRIBE_CACHE_MAX_ENTRIES` (2000), applied at start-up and on every
write. To look or clean up now:

```bash
mediascribe cache stats
mediascribe cache prune --dry-run      # what the configured limits would remove
mediascribe cache prune                # do it
mediascribe cache prune --all          # clear every cached transcript
```

In Docker: `docker exec <container> mediascribe cache stats`. See
[configuration](configuration.md#cache) for the flags. Work folders of running
servers are never touched.

Whisper models are **not** managed by this command. They live in the Hugging Face
cache: `HF_HOME` or `~/.cache/huggingface` natively, the `/data/models` volume in
Docker. To free space, run `huggingface-cli delete-cache` (interactive), or
delete the model's `models--<owner>--<name>` folder under `hub/` in that cache
while no server is using it. A deleted model is downloaded again on next use.

## Notes are not saved

`notes_enabled: false` means `MEDIASCRIBE_NOTES_DIR` is unset. In Docker the mounted
host folder must be writable by UID 10001. Fetch the transcripts with
`get_transcript` before calling `export_note`.
