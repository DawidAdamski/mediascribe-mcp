# Security

> Stub. The full threat model (network boundary, SSRF, file system, DoS,
> leaks, prompt injection, cookies) is written in a later step; this page
> currently records the known limitations of the server.

## Known limitations

- **Background tasks (Tasks extension) live in memory.** Task state and results
  are kept in an in-process store for one hour after a task finishes
  (`execution_ttl`), and at most `YTMCP_MAX_ACTIVE_JOBS` tasks run at once. The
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
