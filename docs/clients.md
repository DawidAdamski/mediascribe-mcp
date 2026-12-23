# Connecting clients

The server offers the tools listed in the [README](../README.md): `video_info`,
`get_transcript`, `playlist_info`, `transcribe_playlist`, `start_job`,
`job_status`, `export_note`, `transcribe_file` (stdio with media folders only)
and `server_status`. Replace `https://mediascribe.example.com` below with your own address
(or `http://127.0.0.1:8000` locally) and `<token>` with the token.

For other agent harnesses (the ones `ollama launch` starts, and Unsloth Studio) see
[harnesses.md](harnesses.md).

## Claude Code

HTTP (the Docker setup):

```bash
claude mcp add --transport http mediascribe https://mediascribe.example.com/mcp \
  --header "Authorization: Bearer <token>"
```

stdio (runs the server as a child process, no token needed):

```bash
claude mcp add mediascribe -- uv run --directory /path/to/mediascribe-mcp --extra mlx mediascribe serve
```

The package is not on PyPI yet, so use a checkout and an absolute path. Drop
`--extra mlx` where Metal is not available. Set options with `-e`, before the
server name and with `--` before the command:

```bash
claude mcp add -e MEDIASCRIBE_NOTES_DIR=/path/to/notes mediascribe -- \
  uv run --directory /path/to/mediascribe-mcp --extra mlx mediascribe serve
```

## Claude Desktop

Remote HTTP servers are added as a custom connector in Settings, if your plan
supports it. Otherwise use stdio in `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "mediascribe": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/mediascribe-mcp", "--extra", "mlx",
               "mediascribe", "serve"],
      "env": { "MEDIASCRIBE_NOTES_DIR": "/path/to/notes" }
    }
  }
}
```

## Any MCP client

- Transport: streamable HTTP, URL `https://mediascribe.example.com/mcp`, stateless.
- Header: `Authorization: Bearer <token>` on every request. Missing or wrong
  token gives `401`.
- For stdio: command `mediascribe serve` (from a checkout via `uv run --directory /path/to/mediascribe-mcp mediascribe serve`; not on PyPI yet).

## Clients without Skills

The bundled skills use the MCP Skills extension. A client that does not support it
still gets the same instructions as prompts: `youtube_video` (arguments `url`,
`request`), `youtube_playlist_synthesis` (`url`, `request`) and
`youtube_playlist_per_video` (`url`, `request`, `interactive`). In Claude Code
they appear as `/mcp__mediascribe__youtube_video` and so on (the part after `mcp__` is the
name you gave the server).

## Clients without background Tasks

`get_transcript` and `transcribe_playlist` run as background tasks in clients that
support the Tasks extension, with progress messages. In other clients the call
blocks; if the client sends a `progressToken`, it gets MCP progress notifications
for each stage and, for a playlist, `done/total` per video. A Whisper run can still
hit the client's timeout. Use `start_job` for a video for which `video_info` shows
`needs_whisper: true`, a playlist of more than 10 videos, or `mode="whisper"`
(`kind="transcript"` or `"playlist"`), then poll `job_status` with the returned
`job_id`; when the job is done `job_status` returns the first page of the
transcript (follow `next_offset`) or the playlist index. Job state lives in
memory and is lost when the server restarts.
