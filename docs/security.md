# Security

> Stub. The full threat model (network boundary, SSRF, file system, DoS,
> leaks, prompt injection, cookies) is written in a later step; this page
> currently records the known limitations of the server.

## Known limitations

- **Background tasks (Tasks extension) live in memory.** Task state and results
  are kept in an in-process store for one hour after a task finishes
  (`execution_ttl`), and at most `YTMCP_MAX_ACTIVE_JOBS` tasks run at once.
  Playlist runs share one cap: `transcribe_playlist` tasks and `start_job`
  jobs together never exceed `YTMCP_MAX_ACTIVE_JOBS` (the rest get `[busy]`);
  Whisper runs themselves are capped by `YTMCP_MAX_CONCURRENT_JOBS`. The
  number of *queued or finished* task records is not capped by FastMCP Tasks
  4.2.7; over HTTP it is bounded in practice by the request rate limit
  (`YTMCP_RATE_LIMIT_PER_MIN`) and the one-hour retention. A task record also
  holds a snapshot of the caller's request context (including the bearer
  token) unencrypted, in process memory only.
- **No progress for joined Whisper runs.** When two requests ask for the same
  video and language at the same time, the second one joins the first run and
  gets its result, but no progress messages.
- **Local files without ffprobe.** `transcribe_file` enforces
  `YTMCP_MAX_DURATION_MIN` through `ffprobe`. When `ffprobe` is not installed
  (or reports no duration), only the Whisper timeout
  (`YTMCP_WHISPER_TIMEOUT_MIN`) bounds the job.
- **Language matching in the cache is exact.** A cached `en-us` transcript is
  not reused for a request with `lang="en"` (a new caption fetch happens).
- **Progress in foreground calls.** Progress messages reach clients that run
  long tools as background tasks; a plain blocking call gets no progress.
- **Shutdown waits for a running in-process Whisper run.** Stopping the server
  refuses new work, but a transcription already running (for example with the
  `mlx` backend) is not interrupted: the process exits once it finishes, at most
  after `YTMCP_WHISPER_TIMEOUT_MIN`.
- **FastMCP's own log lines are not redacted.** Our logger (`yt_transcript_mcp`,
  including tool-call errors) masks the auth and remote Whisper tokens. FastMCP
  also logs on its own logger to stderr: server start-up (name, transport),
  tool/resource names and URIs of failed calls, and tracebacks of unexpected
  exceptions. Tokens are not part of these messages, but treat stderr logs as
  internal.
- **HTTP connection limit.** uvicorn accepts at most
  `max(16, 4 x YTMCP_MAX_ACTIVE_JOBS)` concurrent connections (503 beyond that),
  so unauthenticated clients can hold at most that many request bodies of up to
  `YTMCP_MAX_REQUEST_BYTES` each.
