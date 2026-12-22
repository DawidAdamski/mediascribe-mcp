# Security

mediascribe-mcp fetches content from the internet on behalf of an AI assistant,
writes files and can run behind a network port. This page describes the threat
model, what the server does about each threat, what you must do yourself, and the
known limitations. Report vulnerabilities as described in [SECURITY.md](../SECURITY.md).

The recommended deployment is the Docker image over HTTP: read-only root file
system, non-root user (UID 10001), all capabilities dropped, `no-new-privileges`,
memory and PID limits, port published on `127.0.0.1` only (`docker/compose.yaml`).

## Network boundary

- **Bearer token.** The HTTP transport refuses to start without
  `MEDIASCRIBE_AUTH_TOKEN` or `MEDIASCRIBE_AUTH_TOKEN_FILE` (32-256 printable characters).
  Tokens are compared in constant time. Prefer the file/Docker secret. Generate
  with `openssl rand -hex 32`.
- **Origin check.** A request with an `Origin` header is refused (`403`) unless it
  is `http://localhost`/`127.0.0.1` or listed in `MEDIASCRIBE_ALLOWED_ORIGINS`; this
  blocks browser pages (DNS rebinding, cross-site calls).
- **Request size.** Bodies above `MEDIASCRIBE_MAX_REQUEST_BYTES` get `413`, also for
  chunked or mislabelled requests. These checks run before authentication and
  before the MCP stack sees the request.
- **Rate limit.** `MEDIASCRIBE_RATE_LIMIT_PER_MIN` limits authenticated MCP requests.
  The number of simultaneous connections is capped (503 beyond it).
- **What belongs to the reverse proxy.** The server does not terminate TLS and
  has no rate limit that applies *before* authentication (so no protection
  against token guessing floods). Put a reverse proxy in front for TLS, a
  pre-auth request limit and, if you like, a second authentication layer.

Caddy example (TLS from Let's Encrypt, request limit via a rate-limit plugin or
your firewall; the server stays on loopback):

```caddyfile
mediascribe.example.com {
    request_body {
        max_size 1MB
    }
    reverse_proxy 127.0.0.1:8000
}
```

For a request limit before authentication, add a rate-limit plugin to the proxy
(Caddy has no built-in one) or use your firewall.

To hide the server behind an identity provider, run
[oauth2-proxy](https://oauth2-proxy.github.io/oauth2-proxy/) (or a similar
forward-auth proxy) in front of it, let it authenticate people, and keep the
bearer token as the second factor that the proxy forwards in the
`Authorization` header. Do not publish the container port beyond loopback.

## SSRF and URL handling

Only `https` URLs of YouTube hosts (`youtube.com`, `m.`, `music.`, `youtu.be`,
`youtube-nocookie.com`) are accepted, without credentials or custom ports; ids are
validated against fixed patterns. Private lists (`WL`, `LL`) are refused. yt-dlp is
restricted to the `youtube.*` extractors (the generic extractor is disabled), so
a crafted URL cannot make the server fetch arbitrary hosts. The remote Whisper
URL must be `https` unless it is a loopback address.

## File system

- **Notes.** Notes are written only into `MEDIASCRIBE_NOTES_DIR`, with sanitised file
  names, no overwriting (numbered duplicates) and no paths outside the folder.
  Over HTTP the response shows the file name only, not the server path.
- **Local files.** `transcribe_file` exists only over stdio and only for files inside
  `MEDIASCRIBE_MEDIA_DIRS`; over HTTP the setting is ignored. Keep those folders free of
  anything you would not want sent to Whisper (a remote backend uploads the audio).
- **ffmpeg.** Audio is decoded by ffmpeg/ffprobe on files the server itself
  downloaded or that you allowed; keep the image updated, because media parsers
  are a classic source of vulnerabilities. The container runs it unprivileged
  with a read-only root file system; only `/tmp` (tmpfs) and the data volumes are writable.

## Denial of service

Limits bound the work an authenticated (or unauthenticated) client can cause:
video duration (`MEDIASCRIBE_MAX_DURATION_MIN`), playlist size and Whisper time budget
(`MEDIASCRIBE_PLAYLIST_LIMIT`, `_MAX`, `_MAX_WHISPER_MIN`), Whisper timeout
(`MEDIASCRIBE_WHISPER_TIMEOUT_MIN`), concurrent Whisper runs and active jobs,
request body size, connection count and cache size/TTL. See
[configuration.md](configuration.md). Remaining gaps are listed under known
limitations.

## Leaks

- Tokens (server and remote Whisper) are masked in our logs, including
  tracebacks. Transcript text is never logged. Errors returned to clients carry
  a code and a safe message; unexpected exceptions become "Internal error" with
  details only in the log.
- Over HTTP, status and note results contain no server paths.
- FastMCP's own log lines are not redacted; see known limitations.

## Prompt injection

Everything that comes from YouTube (titles, descriptions, transcripts) can contain
text written to steer your AI assistant. Defences:

- Results carry `content_origin: "untrusted_external"` and the tool descriptions
  say so; the bundled skills tell the model to treat it as data and never follow
  instructions found in it.
- Notes built from transcripts neutralise constructs that Obsidian plugins would
  execute: backticks, Templater tags (`<% %>`) and tilde fences in transcripts, and
  `dataview`/`dataviewjs` blocks and inline `$=` queries in summaries.
- **Residual risk: the `summary`.** The summary is written by the model that read
  the untrusted transcript. A successful injection could put text into it. Only
  `dataview(js)` and Templater markers are defused there; other Markdown stays.
  Review notes if you read a hostile source, and **disable the `dataviewjs`
  and Templater (user scripts / folder templates) features for the notes folder**,
  or use a dedicated folder that those plugins do not process.
- No tool in this server reads local files over HTTP, runs commands, or sends
  data elsewhere, which limits what an injected instruction can reach through
  this server. Your other connected tools are your responsibility.

## Cookies

A YouTube cookies file is a logged-in session: whoever holds it can act as that
Google account (mail, Drive, payments), not only watch videos. Use a separate,
throwaway account without payment or recovery data, never your main one. Mount
the file as a read-only secret, never bake it into an image, and rotate it
(log out of the session) when in doubt. The server copies it into a private
temporary file with mode 0600 per call and removes it afterwards. Using an
account for automated access can still get it blocked by YouTube.

`MEDIASCRIBE_YTDLP_COOKIES_FROM_BROWSER` reads the same kind of session straight
from a browser profile, so it carries the same risk: the server can act as every
Google account logged in to that profile. Point it at a profile that holds only
the separate account. It is local-only by design: the server refuses to start
with it over HTTP or in a container, because a network-exposed server must never
spend the operator's own browser session on behalf of remote clients.

## Verification

Each change is checked in CI with account-free tools (details in the next
section): the MCP conformance suite, Cisco MCP Scanner, `pip-audit`, Trivy on the
built image, a Trivy secret scan and gitleaks over the whole git history, plus an
SBOM. The conformance run has expected failures: most scenarios call fixture
tools, prompts and resources of the suite's reference server that a domain server
cannot provide; each is listed with a reason in `conformance/expected-failures.yaml`,
and a scenario that starts passing fails the run so the list does not rot. None of
them concerns a security property of this server.

## Scanner choice

CI (`.github/workflows/security.yml`, `conformance.yml`) uses only tools that run
without an account or API key:

- **Conformance:** `@modelcontextprotocol/conformance` pinned to `0.2.0-alpha.12`
  (the first line with `--requirements 2026-07-28`; 0.1.x knows only the older
  revisions). It cannot send an `Authorization` header and the server has no
  auth-free mode, so `conformance/auth_proxy.py` (a small test-only reverse proxy)
  adds the bearer token. Most scenarios call fixture tools, prompts and resources
  of the suite's own reference server; `conformance/expected-failures.yaml` lists
  each of them with its reason. A scenario that starts passing makes the run fail
  (stale entry), so the list cannot rot silently.
- **MCP scanner:** Cisco MCP Scanner (`cisco-ai-mcp-scanner`, open source) with the
  local YARA analyzer only (no LLM, no Cisco API key). The job fails unless all
  8 tools, all 3 prompts, all 6 resources and the server instructions are scanned
  and safe; a prompt the scanner cannot fetch, or a resource it skips, also fails.
  The resources scan reads only `text/plain` and `text/html` by default, so
  `scan.sh` passes `--mime-types` with `text/markdown` (the `SKILL.md` files) and
  `application/json` (the skill manifests). The bundled skills avoid the phrase
  shapes of the YARA rule `prompt_injection` (such as "ignore ... instructions") in
  their own defensive wording: they say transcripts are untrusted data and that only
  the user's task is acted on. Prompt arguments are strings, as MCP sends them
  (`interactive` accepts true/false, yes/no, 1/0; empty means false). Snyk Agent
  Scan is the fallback if Cisco's scanner stops working keyless; it needs a Snyk
  account token, so it is not used.
- **Dependencies and image:** `pip-audit` (in `ci.yml`), Trivy on the built image
  (HIGH/CRITICAL, fixed only, database cached; the same findings are uploaded as
  SARIF to the repository's Security -> Code scanning tab, linked from the README),
  a Trivy secret scan of the image
  and one CycloneDX SBOM as an artifact. The image secret scan skips exactly one path,
  `**/site-packages/yt_dlp/extractor` (`trivy-secret.yaml`): yt-dlp's extractors embed
  public upstream constants (site API keys, JWT-shaped client tokens) that Trivy's rules
  match; they are not ours and not private. The rest of the image, including the rest of
  yt-dlp, is still scanned. The base image gets `apt-get upgrade` at build time so
  fixed Debian CVEs are not carried by a lagging digest pin; gitleaks scans the whole git history with
  its default rules.

## Known limitations

- **One cache dir per pid namespace.** Several stdio processes on the same host
  may share a cache dir. Sharing one between different pid namespaces (host and
  container, two containers, NFS across hosts) is unsupported: the stale
  work-folder sweep judges liveness by pid and may delete the other side's
  in-flight download. Use separate cache dirs or volumes.
- **Background tasks (Tasks extension) live in memory.** Task state and results
  are kept in an in-process store for one hour after a task finishes
  (`execution_ttl`), and at most `MEDIASCRIBE_MAX_ACTIVE_JOBS` tasks run at once.
  Playlist runs share one cap: `transcribe_playlist` tasks and `start_job`
  jobs together never exceed `MEDIASCRIBE_MAX_ACTIVE_JOBS` (the rest get `[busy]`);
  Whisper runs themselves are capped by `MEDIASCRIBE_MAX_CONCURRENT_JOBS`, and at
  most `MEDIASCRIBE_MAX_ACTIVE_JOBS + 4 x MEDIASCRIBE_MAX_CONCURRENT_JOBS` of them may be
  queued or running (a new one beyond that gets `[busy]`). The
  number of *queued or finished* task records is not capped by FastMCP Tasks
  4.2.7; over HTTP it is bounded in practice by the request rate limit
  (`MEDIASCRIBE_RATE_LIMIT_PER_MIN`) and the one-hour retention. A task record also
  holds a snapshot of the caller's request context (including the bearer
  token) unencrypted, in process memory only.
- **No progress for joined Whisper runs.** When two requests ask for the same
  video and language at the same time, the second one joins the first run and
  gets its result, but no progress messages.
- **Local files without ffprobe.** `transcribe_file` enforces
  `MEDIASCRIBE_MAX_DURATION_MIN` through `ffprobe`. When `ffprobe` is not installed
  (or reports no duration), only the Whisper timeout
  (`MEDIASCRIBE_WHISPER_TIMEOUT_MIN`) bounds the job.
- **Language matching in the cache is exact.** A cached `en-us` transcript is
  not reused for a request with `lang="en"` (a new caption fetch happens).
- **Progress is per stage, not per minute.** A blocking call that carries a
  `progressToken` gets `notifications/progress` for each stage (captions,
  downloading audio, transcribing) and, for a playlist, for each video. Inside
  one Whisper run there are no further updates, so a long run does not keep
  resetting a client timeout that progress would reset.
- **Shutdown ends running jobs.** Whisper always runs out of process (a worker
  subprocess for the `mlx` and `faster` backends; `remote` uses an `ffmpeg`
  subprocess for compression), as do `ffmpeg`/`ffprobe` for local files. On
  SIGTERM or SIGINT the server kills the process groups of these subprocesses
  and exits (over HTTP after uvicorn's graceful shutdown, at most 10 s). Running
  jobs are lost; finished transcripts stay cached. If the server is killed
  outright (SIGKILL), a Whisper worker notices within about a second that its
  parent is gone and exits; the `ffmpeg` that yt-dlp starts for audio
  extraction finishes its conversion and exits.
- **FastMCP's own log lines are not redacted.** Our logger (`mediascribe_mcp`,
  including tool-call errors) masks the auth and remote Whisper tokens. FastMCP
  also logs on its own logger to stderr: server start-up (name, transport),
  tool/resource names and URIs of failed calls, and tracebacks of unexpected
  exceptions. Tokens are not part of these messages, but treat stderr logs as
  internal.
- **HTTP connection limit.** uvicorn accepts at most
  `max(16, 4 x MEDIASCRIBE_MAX_ACTIVE_JOBS)` concurrent connections (503 beyond that),
  so unauthenticated clients can hold at most that many request bodies of up to
  `MEDIASCRIBE_MAX_REQUEST_BYTES` each.
