# Connecting clients

The server offers the tools listed in the [README](../README.md): `video_info`,
`get_transcript`, `playlist_info`, `transcribe_playlist`, `start_job`,
`job_status`, `export_note`, `transcribe_file` (stdio with media folders only)
and `server_status`. Replace `https://yt.example.com` below with your own address
(or `http://127.0.0.1:8000` locally) and `<token>` with the token.

## Claude Code

HTTP (the Docker setup):

```bash
claude mcp add --transport http yt https://yt.example.com/mcp \
  --header "Authorization: Bearer <token>"
```

stdio (runs the server as a child process, no token needed):

```bash
claude mcp add yt -- uv run --directory /path/to/yt-transcript-mcp --extra mlx yt-transcript-mcp serve
```

The package is not on PyPI yet, so use a checkout and an absolute path. Drop
`--extra mlx` where Metal is not available. Set options with `-e`, before the
server name and with `--` before the command:

```bash
claude mcp add -e YTMCP_NOTES_DIR=/path/to/notes yt -- \
  uv run --directory /path/to/yt-transcript-mcp --extra mlx yt-transcript-mcp serve
```

## Claude Desktop

Remote HTTP servers are added as a custom connector in Settings, if your plan
supports it. Otherwise use stdio in `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "yt": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/yt-transcript-mcp", "--extra", "mlx",
               "yt-transcript-mcp", "serve"],
      "env": { "YTMCP_NOTES_DIR": "/path/to/notes" }
    }
  }
}
```

## Any MCP client

- Transport: streamable HTTP, URL `https://yt.example.com/mcp`, stateless.
- Header: `Authorization: Bearer <token>` on every request. Missing or wrong
  token gives `401`.
- For stdio: command `yt-transcript-mcp serve` (from a checkout via `uv run --directory /path/to/yt-transcript-mcp yt-transcript-mcp serve`; not on PyPI yet).

## Hermes

Example entries in the Hermes configuration; the long `timeout` matters because
Whisper runs can take minutes. The HTTP form is not yet verified against Hermes.

```yaml
mcp_servers:
  yt:
    url: "https://yt.example.com/mcp"
    headers:
      Authorization: "Bearer <token>"
    timeout: 900
```

stdio variant:

```yaml
mcp_servers:
  yt:
    command: "uv"
    args: ["run", "--directory", "/path/to/yt-transcript-mcp", "yt-transcript-mcp", "serve"]
    env:
      YTMCP_NOTES_DIR: "/path/to/notes"
    timeout: 900
```

## Clients without Skills

The bundled skills use the MCP Skills extension. A client that does not support it
still gets the same instructions as prompts: `youtube_video` (arguments `url`,
`request`), `youtube_playlist_synthesis` (`url`, `request`) and
`youtube_playlist_per_video` (`url`, `request`, `interactive`). In Claude Code
they appear as `/mcp__yt__youtube_video` and so on (the part after `mcp__` is the
name you gave the server).

## Clients without background Tasks

`get_transcript` and `transcribe_playlist` run as background tasks in clients that
support the Tasks extension, with progress messages. In other clients a Whisper
run blocks the call and may hit the client's timeout. Use `start_job`
(`kind="transcript"` or `"playlist"`), then poll `job_status` with the returned
`job_id`; when the job is done `job_status` returns the first page of the
transcript (follow `next_offset`) or the playlist index. Job state lives in
memory and is lost when the server restarts.
