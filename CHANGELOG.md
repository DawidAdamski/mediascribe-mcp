# Changelog

## [0.1.0]

First public release: MCP server for YouTube transcripts (captions first, Whisper
fallback), stdio and authenticated HTTP transports, bundled skills, hardened container image.

Highlights:

- Tools: `video_info`, `get_transcript`, `playlist_info`, `transcribe_playlist`,
  `start_job`, `job_status`, `export_note`, `transcribe_file`, `server_status`;
  cached transcripts as `transcript://{video_id}.md` resources.
- Whisper backends: `mlx`, `faster` (CPU/CUDA) and a remote OpenAI-compatible API.
- Three bundled skills with prompt fallbacks.
- Hardened Docker image (CPU, plus a CUDA overlay), bearer-token auth, Origin and
  request-size guard, rate limit.
- User, security and client documentation (`docs/`).

