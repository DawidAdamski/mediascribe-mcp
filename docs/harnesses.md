# Using mediascribe from other agent harnesses

mediascribe is a plain MCP server, so any agent harness with an MCP client can
use it. This page covers the harnesses that `ollama launch` can start
(as listed by `ollama launch --help` in Ollama 0.40.21) plus Unsloth Studio.

**How `ollama launch` fits in.** `ollama launch <harness>` installs or starts
the harness and points it at a local or cloud Ollama model. It does not set up
MCP servers. Each harness reads MCP servers from its own configuration, so you add
mediascribe there once and it works whether or not the harness was started
through Ollama. The examples below use these placeholders:

- stdio: `uv run --directory /path/to/mediascribe-mcp --extra mlx mediascribe serve`
  (drop `--extra mlx` where Metal is not available; local files work only over
  stdio, from the folders in `MEDIASCRIBE_MEDIA_DIRS`)
- HTTP: `https://mediascribe.example.com/mcp` (or `http://127.0.0.1:8000/mcp`
  for the local Docker setup), with the header `Authorization: Bearer <token>`.
  The token is read from the environment variable `$MEDIASCRIBE_TOKEN` wherever
  the harness supports that.

Never commit a file that holds a literal token.

## Things that apply to every harness

- **Tool calling.** The model has to support tool calling. With Ollama, pick a
  model from <https://ollama.com/search?c=tools>. Ollama recommends a context
  window of at least 64k tokens for most of these harnesses (32k for Cline).
- **Long transcripts.** `get_transcript` returns pages. Small local models
  tend to stop after the first page or lose track across pages. Ask for a specific
  part, or tell the model to follow `next_offset` until it is empty.
- **Long Whisper runs.** A video without captions can take minutes to
  transcribe. Of the harnesses checked, only Claude Code documents support for the
  MCP Tasks extension. In every other harness `get_transcript` and `transcribe_playlist` block until they
  finish, so either raise the harness's tool timeout (listed per harness below) or
  ask the model to use `start_job` and poll `job_status`. With a 60-second default
  timeout (Codex/ChatGPT, DeepSeek Harness, OpenClaw, Pi; Cline's 60 s default is
  unverified), use the job tools.
- **Skills.** Of the harnesses checked, only Claude Code documents the MCP Skills extension
  (`skill://…`). Most other harnesses have their own `SKILL.md` folders. Copy or
  symlink the three folders from `src/mediascribe_mcp/skills/` into the directory
  listed for that harness; they name tools without a server prefix. If a harness
  does neither, use the MCP prompts `youtube_video`, `youtube_playlist_synthesis`
  and `youtube_playlist_per_video`, or just ask in plain words.
- **Untrusted content.** Transcripts are external data. Keep the harness's tool
  approval on for tools that write (`export_note`).

## Capability matrix

"Doc" means the vendor's documentation says so. "n/d" means the documentation
does not mention it (treat as unsupported until tested). Skills: "ext" = MCP
Skills extension, "dir" = harness's own `SKILL.md` folders (copy ours).

| Harness (`ollama launch`) | MCP stdio | MCP HTTP + headers | Prompts | Skills | Tasks | Config location | Verified |
|---|---|---|---|---|---|---|---|
| Claude Code (`claude`) | yes | yes | yes, `/` commands | ext (not with Ollama), dir | yes (see notes) | `claude mcp add`, `~/.claude.json`, `.mcp.json` | yes |
| ChatGPT / Codex app (`chatgpt`) | yes | yes | n/d | dir | n/d | `~/.codex/config.toml` (shared with Codex CLI) | yes |
| Codex CLI (`codex`) | yes | yes (`bearer_token_env_var`) | n/d | dir | n/d | `~/.codex/config.toml` | yes |
| Hermes Agent (`hermes`) | yes | yes | yes, via tools | dir | n/d | `~/.hermes/config.yaml` | yes |
| Hermes Desktop (`hermes-desktop`) | yes | yes | yes, via tools | dir | n/d | same as Hermes Agent | yes (via Ollama docs) |
| OpenClaw (`openclaw`) | yes | yes | yes, via tools | dir | n/d | `~/.openclaw/openclaw.json` (`mcp.servers`) | yes |
| OpenCode (`opencode`) | yes | yes | yes, `/` commands | dir | n/d | `opencode.jsonc` / `~/.config/opencode/opencode.json` | yes |
| GitHub Copilot CLI (`copilot`) | yes | yes | n/d | dir | n/d | `~/.copilot/mcp-config.json` | yes |
| OMP / Oh My Pi (`omp`) | yes | yes | yes (`/mcp prompts`) | dir | n/d | `~/.omp/agent/mcp.json` | yes |
| Factory Droid (`droid`) | yes | yes | n/d | dir | n/d | `~/.factory/mcp.json` | yes |
| DeepSeek Harness (`dsh`) | yes | yes | no (doc: unsupported) | dir | n/d | Cordis patch, `$DSH_HOME/cordis.patch.yml` | yes |
| Kimi Code CLI (`kimi`) | yes | yes (`bearerTokenEnvVar`) | n/d | dir | n/d | `~/.kimi-code/mcp.json` | yes |
| Muse Code (`muse`) | yes | yes | listed (how surfaced unverified) | dir | n/d | `~/.config/muse/settings.json` | partly (key spelling varies) |
| Pi (`pi`) | yes | yes (`--bearer-token-env-var`) | n/d | dir | n/d | `~/.pi/agent/mcp.json` | yes |
| Pool (`pool`) | yes | yes | n/d | dir | n/d | `~/.config/poolside/settings.yaml` | yes |
| Cline CLI (`cline`) | yes | yes | n/d | dir | n/d | `~/.cline/data/settings/cline_mcp_settings.json` | yes (timeout default unverified) |
| Qwen Code (`qwen`) | yes | yes | yes, `/` commands | dir | n/d | `~/.qwen/settings.json` | yes |
| VS Code (`vscode`) | yes | yes | only in the deprecated Local harness | unverified | n/d | `~/.copilot/mcp-config.json` or `mcp.json` | partly |
| Unsloth Studio | yes (local command) | yes (custom header) | n/d | n/d | n/d | Chat UI, MCP menu | yes |

According to their documentation, all 19 support MCP tools natively (built in or
through a bundled plugin, as in DeepSeek Harness).

---

## Claude Code (`ollama launch claude`)

Same as [clients.md](clients.md#claude-code):

```bash
claude mcp add --transport http mediascribe https://mediascribe.example.com/mcp \
  --header "Authorization: Bearer $MEDIASCRIBE_TOKEN"
claude mcp add mediascribe -- uv run --directory /path/to/mediascribe-mcp --extra mlx mediascribe serve
```

In `.mcp.json`, `${MEDIASCRIBE_TOKEN}` is expanded, and an HTTP entry needs
`"type": "http"` (an entry with no `type` is read as stdio).

- **Prompts.** Prompts show up as `/mediascribe:youtube_video (MCP)`. Typing
  `/mcp__mediascribe__youtube_video` also works.
- **Resources.** Resources are offered as `@mediascribe:transcript://…` mentions.
- **Skills over MCP** (public beta, v2.1.331+) need a direct connection to
  Anthropic. The docs list a custom `ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN`
  as unsupported, and Ollama's manual-setup page for Claude Code sets both (which is
  what `ollama launch claude` configures). With Ollama, use the prompts
  above or copy the skills to `~/.claude/skills/`.
- **Tasks.** Supported on protocol 2026-07-28 (terminal v2.1.304+). With
  feature-flag fetching off, the docs require an interactive terminal session on
  v2.1.317+. Whether an Ollama-backed session fetches feature flags is unverified.
  If a Whisper call blocks, use `start_job`.
- **Timeouts.** `MCP_TOOL_TIMEOUT` (default about 28 h), or a per-server
  `"timeout"` in milliseconds. The idle timeout (`CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT`,
  in ms) defaults to 5 min for HTTP and 30 min for stdio. A per-server `timeout` of
  1000 ms or more also acts as the minimum idle window (per the Claude Code MCP docs).

## ChatGPT desktop / Codex app (`ollama launch chatgpt`) and Codex CLI (`ollama launch codex`)

The ChatGPT desktop app (Codex mode), the Codex CLI and the IDE extension share
`~/.codex/config.toml`. A project `.codex/config.toml` is read only in trusted
projects.

```toml
[mcp_servers.mediascribe]
command = "uv"
args = ["run", "--directory", "/path/to/mediascribe-mcp", "--extra", "mlx", "mediascribe", "serve"]
tool_timeout_sec = 1800    # default 60

# or, for HTTP (use one of the two blocks per name):
[mcp_servers.mediascribe-http]
url = "https://mediascribe.example.com/mcp"
bearer_token_env_var = "MEDIASCRIBE_TOKEN"
tool_timeout_sec = 1800
```

The stdio form can also be added with
`codex mcp add mediascribe -- uv run --directory /path/to/mediascribe-mcp --extra mlx mediascribe serve`.

- **Timeouts.** `tool_timeout_sec` defaults to 60 seconds and `startup_timeout_sec`
  to 10. Raise the tool timeout or use `start_job`.
- **Prompts, resources, Tasks.** The MCP page does not mention them (n/d).
- **Skills.** Copy the folders to `~/.agents/skills/` or to a repository's
  `.agents/skills/`.
- **Ollama caveat.** `ollama launch codex` runs Codex with
  `--profile ollama-launch`, from `~/.codex/ollama-launch.config.toml`. Whether the
  `mcp_servers` in `config.toml` are also loaded under that profile is unverified;
  check with `/mcp` in the session.

## Hermes Agent (`ollama launch hermes`) and Hermes Desktop (`ollama launch hermes-desktop`)

Hermes Desktop uses the same configuration, skills and memory as the Hermes CLI.

`~/.hermes/config.yaml`:

```yaml
mcp_servers:
  mediascribe:
    command: "uv"
    args: ["run", "--directory", "/path/to/mediascribe-mcp", "--extra", "mlx", "mediascribe", "serve"]
    timeout: 1800          # tool call timeout in seconds, default 300

  # or, for HTTP:
  mediascribe-http:
    url: "https://mediascribe.example.com/mcp"
    headers:
      Authorization: "Bearer ${MEDIASCRIBE_TOKEN}"
    timeout: 1800
```

Put `MEDIASCRIBE_TOKEN=...` in `~/.hermes/.env`. If the variable is unset, Hermes
refuses to connect rather than sending the literal placeholder. As an alternative,
run `hermes mcp add mediascribe --url https://mediascribe.example.com/mcp`, which
asks about authentication. Run `/reload-mcp` after editing.

- **Prompts and resources.** They become tools the model calls itself:
  `mcp__mediascribe__list_prompts`, `get_prompt`, `list_resources` and
  `read_resource`. They are not slash commands.
- **Skills.** Copy the folders to `~/.hermes/skills/`, or list a directory under
  `skills.external_dirs`. The MCP Skills extension and Tasks are not documented.

## OpenClaw (`ollama launch openclaw`)

`~/.openclaw/openclaw.json` (JSON5):

```json5
{
  mcp: {
    servers: {
      mediascribe: {
        url: "https://mediascribe.example.com/mcp",
        transport: "streamable-http",
        headers: { Authorization: "Bearer ${MEDIASCRIBE_TOKEN}" },
        requestTimeoutMs: 1800000, // default 60 s
      },
    },
  },
}
```

stdio:

```bash
openclaw mcp set mediascribe '{"command":"uv","args":["run","--directory","/path/to/mediascribe-mcp","--extra","mlx","mediascribe","serve"]}'
```

- **Prompts and resources.** They appear as utility tools (`prompts_list`,
  `prompts_get`, `resources_list`, `resources_read`).
- **Skills.** Copy the folders to `~/.openclaw/skills/` or `~/.agents/skills/`.
- **Gateway environment (unverified).** OpenClaw runs a gateway daemon, so the
  token variable may need to be visible to that daemon and not only to your shell.

## OpenCode (`ollama launch opencode`)

`ollama launch opencode` passes an inline model config and keeps
`~/.config/opencode/opencode.json`, so MCP servers defined there still apply.
Current OpenCode puts servers under `mcp.servers`:

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "mediascribe": {
        "type": "local",
        "command": ["uv", "run", "--directory", "/path/to/mediascribe-mcp", "--extra", "mlx", "mediascribe", "serve"]
      },
      "mediascribe-http": {
        "type": "remote",
        "url": "https://mediascribe.example.com/mcp",
        "oauth": false,
        "headers": { "Authorization": "Bearer {env:MEDIASCRIBE_TOKEN}" }
      }
    }
  }
}
```

- **Remote servers.** OAuth is on by default for remote servers, so set
  `"oauth": false` when using the bearer token. Use the `{env:NAME}` syntax:
  `$NAME` is not expanded.
- **Timeouts.** The execution timeout defaults to 12 hours, so no change is needed.
- **Prompts and resources.** Prompts become `/mediascribe:youtube_video` and so
  on. Resources are read through `list_mcp_resources` and `read_mcp_resource`.
- **Skills.** Copy the folders to `~/.config/opencode/skills/`. OpenCode also
  reads `~/.claude/skills` and `~/.agents/skills`.

## GitHub Copilot CLI (`ollama launch copilot`)

```bash
copilot mcp add mediascribe -- uv run --directory /path/to/mediascribe-mcp --extra mlx mediascribe serve
copilot mcp add --transport http --header "Authorization: Bearer $MEDIASCRIBE_TOKEN" \
  mediascribe https://mediascribe.example.com/mcp
```

Or edit `~/.copilot/mcp-config.json`, where `${VAR}` references are supported:

```json
{
  "mcpServers": {
    "mediascribe": {
      "type": "http",
      "url": "https://mediascribe.example.com/mcp",
      "headers": { "Authorization": "Bearer ${MEDIASCRIBE_TOKEN}" },
      "tools": ["*"]
    }
  }
}
```

For stdio, use `"type": "local"` with `command` and `args`.

- **Timeouts.** `copilot mcp add` takes `--timeout MS`. The matching JSON key is
  unverified.
- **Prompts, resources, Tasks.** n/d.
- **Skills.** Copy the folders to `~/.copilot/skills/` or `~/.agents/skills/`.
- **VS Code config.** Copilot CLI does not read `.vscode/mcp.json`.

## OMP / Oh My Pi (`ollama launch omp`)

User file `~/.omp/agent/mcp.json`, project file `.omp/mcp.json`. OMP also reads a
project-root `.mcp.json` / `mcp.json` as a fallback.

```json
{
  "mcpServers": {
    "mediascribe": {
      "type": "stdio",
      "command": "uv",
      "args": ["run", "--directory", "/path/to/mediascribe-mcp", "--extra", "mlx", "mediascribe", "serve"]
    },
    "mediascribe-http": {
      "type": "http",
      "url": "https://mediascribe.example.com/mcp",
      "headers": { "Authorization": "Bearer ${MEDIASCRIBE_TOKEN}" },
      "timeout": 1800000
    }
  }
}
```

- **Timeouts.** `timeout` is in milliseconds. The default is 10 minutes for tool
  calls, and `OMP_MCP_TIMEOUT_MS` overrides every server.
- **Prompts and resources.** Inspect them with `/mcp prompts` and
  `/mcp resources`.
- **Skills.** OMP's `skill://` URLs refer to its own skills, not to the MCP Skills
  extension. Copy our folders to `.agents/skills/`.

## Factory Droid (`ollama launch droid`)

`~/.factory/mcp.json` (user) or `.factory/mcp.json` (project):

```json
{
  "mcpServers": {
    "mediascribe": {
      "type": "stdio",
      "command": "uv",
      "args": ["run", "--directory", "/path/to/mediascribe-mcp", "--extra", "mlx", "mediascribe", "serve"],
      "timeout": 1800000
    },
    "mediascribe-http": {
      "type": "http",
      "url": "https://mediascribe.example.com/mcp",
      "headers": { "Authorization": "Bearer ${MEDIASCRIBE_TOKEN}" },
      "timeout": 1800000
    }
  }
}
```

HTTP from the CLI:
`droid mcp add mediascribe https://mediascribe.example.com/mcp --type http --header "Authorization: Bearer $MEDIASCRIBE_TOKEN"`.

- **Timeouts.** `timeout` (tool call) and `connectTimeout` are in milliseconds. The
  default tool timeout is not stated.
- **Prompts, resources, Tasks.** n/d.
- **Skills.** Copy the folders to `~/.factory/skills/` or `~/.agents/skills/`.

## DeepSeek Harness (`ollama launch dsh`)

A developer preview. Ollama writes only `~/.ollama/launch/dsh/settings.yaml`. MCP
servers are Cordis plugin entries: merge one `insert` patch into
`$DSH_HOME/cordis.patch.yml` (all profiles; `DSH_HOME` defaults to `~/.dsh`), or
pass a file with `dsh web --patch /path/to/file.yml`.

```yaml
- insert:
    - id: mcp-mediascribe
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: mediascribe
        transport: streamable-http
        url: https://mediascribe.example.com/mcp
        headers:
          Authorization: !!js '`Bearer ${process.env.MEDIASCRIBE_TOKEN}`'
        toolCallTimeoutMs: 1800000   # default 60000
```

For stdio, use `transport: stdio`, `command: uv` and `args: [run, --directory, /path/to/mediascribe-mcp, --extra, mlx, mediascribe, serve]`.

- **Prompts.** MCP prompt templates are explicitly unsupported.
- **Resources.** Resources are supported.
- **Environment.** The stdio bridge removes variables that look like credentials
  before it starts the server.
- **Skills.** Copy the folders to `~/.dsh/skills/` or `.agents/skills/`.

## Kimi Code CLI (`ollama launch kimi`)

`~/.kimi-code/mcp.json` (or `$KIMI_CODE_HOME/mcp.json`; project file
`.kimi-code/mcp.json`). You can also use `/mcp-config` in the TUI.

```json
{
  "mcpServers": {
    "mediascribe": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/mediascribe-mcp", "--extra", "mlx", "mediascribe", "serve"],
      "toolTimeoutMs": 1800000
    },
    "mediascribe-http": {
      "url": "https://mediascribe.example.com/mcp",
      "bearerTokenEnvVar": "MEDIASCRIBE_TOKEN",
      "toolTimeoutMs": 1800000
    }
  }
}
```

- **Timeouts.** The global fallback is `tool_timeout_ms` or
  `KIMI_MCP_TOOL_TIMEOUT_MS`. No default is documented.
- **Prompts, Tasks.** n/d.
- **Skills.** Copy the folders to `~/.kimi-code/skills/` or `~/.agents/skills/`.

## Muse Code (`ollama launch muse`)

`$XDG_CONFIG_HOME/muse/settings.json` (default `~/.config/muse/settings.json`).
Meta's user manual uses `mcp_servers` with `transport`. The SDK reference
documents `mcpServers` with `type`, says both spellings are accepted in
`settings.json`, and requires `"schema_version": 1`.

```json
{
  "schema_version": 1,
  "mcp_servers": {
    "mediascribe": {
      "transport": "stdio",
      "command": "uv",
      "args": ["run", "--directory", "/path/to/mediascribe-mcp", "--extra", "mlx", "mediascribe", "serve"],
      "mode": "optional"
    },
    "mediascribe-http": {
      "transport": "streamable_http",
      "url": "https://mediascribe.example.com/mcp",
      "headers": { "Authorization": "Bearer ${MEDIASCRIBE_TOKEN}" },
      "mode": "optional"
    }
  }
}
```

- **`mode`.** Defaults to `required`, which aborts the whole run when the server
  cannot start. `optional` skips it with a warning.
- **Timeouts.** `tool_timeout_sec` (default 300, from the SDK reference; which
  level of the file it belongs to is unverified).
- **Prompts and resources.** They are listed at startup. How they are presented to
  the user is unverified.
- **Sandbox.** MCP tools are not sandboxed.
- **Skills.** Copy the folders to `~/.config/muse/skills/` or `~/.agents/skills/`.
  Muse also reads `~/.claude/skills`.

## Pi (`ollama launch pi`)

```bash
pi mcp add mediascribe -- uv run --directory /path/to/mediascribe-mcp --extra mlx mediascribe serve
pi mcp add mediascribe-http --url https://mediascribe.example.com/mcp --bearer-token-env-var MEDIASCRIBE_TOKEN
pi mcp list
```

Both commands write `~/.pi/agent/mcp.json` (`-l` for `.pi/mcp.json`), which has the
usual `mcpServers` shape with `command`/`args` or `url`/`headers`.

- **Timeouts.** Add `"timeout": 1800` (seconds, default 60). Progress
  notifications reset the timer.
- **Resources.** Read through `list_mcp_resources` and `read_mcp_resource`.
- **Prompts, Tasks.** n/d. Pi does not support elicitation or sampling.
- **Skills.** Copy the folders to `~/.agents/skills/`. Use `/skill:youtube-video`
  to force one.

## Pool (`ollama launch pool`)

```bash
pool mcp add mediascribe -- uv run --directory /path/to/mediascribe-mcp --extra mlx mediascribe serve
pool mcp add --transport http --header "Authorization: Bearer $MEDIASCRIBE_TOKEN" \
  mediascribe https://mediascribe.example.com/mcp
```

The servers are stored in `~/.config/poolside/settings.yaml`. The shell expands the
token, so the file then holds it in plain text:

```yaml
mcp_servers:
  mediascribe:
    transport:
      type: http
      url: https://mediascribe.example.com/mcp
      headers:
        - "Authorization: Bearer <token>"
```

- **Timeouts, prompts, resources, Tasks.** n/d.
- **Skills.** Copy the folders to `~/.config/poolside/skills/` or
  `~/.agents/skills/`. Not inside a local sandbox: user-level skills are not
  mounted there, so use `.poolside/skills/`.

## Cline (`ollama launch cline`, the Cline CLI)

```bash
cline mcp add mediascribe --yes -- uv run --directory /path/to/mediascribe-mcp --extra mlx mediascribe serve
cline mcp add mediascribe-http https://mediascribe.example.com/mcp --transport http \
  --header "Authorization: Bearer $MEDIASCRIBE_TOKEN" --yes
```

The CLI file is `~/.cline/data/settings/cline_mcp_settings.json` (override with
`CLINE_MCP_SETTINGS_PATH`). The IDE extension keeps its own file. For HTTP, set
`"type": "streamableHttp"` explicitly, because omitting it falls back to legacy SSE.
The `timeout` field in this example is unverified (see below):

```json
{
  "mcpServers": {
    "mediascribe-http": {
      "type": "streamableHttp",
      "url": "https://mediascribe.example.com/mcp",
      "headers": { "Authorization": "Bearer <token>" },
      "timeout": 1800
    }
  }
}
```

- **Timeouts.** The official page only says "set request timeouts". The `timeout`
  key (seconds, default 60) comes from a docs mirror and is unverified.
- **Prompts, resources, Tasks.** n/d.
- **Skills.** Copy the folders to `~/.cline/skills/` or `.cline/skills/`.

## Qwen Code (`ollama launch qwen`)

`~/.qwen/settings.json` (user) or `.qwen/settings.json` (project, the default for
`qwen mcp add`):

```json
{
  "mcpServers": {
    "mediascribe": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/mediascribe-mcp", "--extra", "mlx", "mediascribe", "serve"],
      "timeout": 1800000
    },
    "mediascribe-http": {
      "httpUrl": "https://mediascribe.example.com/mcp",
      "headers": { "Authorization": "Bearer <token>" },
      "timeout": 1800000
    }
  }
}
```

The CLI form is
`qwen mcp add --transport http mediascribe https://mediascribe.example.com/mcp --header "Authorization: Bearer $MEDIASCRIBE_TOKEN"`.

- **Timeouts.** `timeout` is in milliseconds, default 600,000 (10 minutes).
- **Environment variables.** `$VAR` expansion is documented for `env`. For
  `headers` it is unverified.
- **Prompts and resources.** Prompts run as slash commands. Resource support is
  limited.
- **Skills.** Copy the folders to `~/.qwen/skills/` or `~/.agents/skills/`.
  `.claude/skills` is not scanned unless you add it to `skills.directories`.

## VS Code (`ollama launch vscode`)

The Ollama extension only adds Ollama models to the VS Code Chat model picker. MCP
is configured in VS Code itself. Current VS Code recommends the native "Copilot
Global" location, `~/.copilot/mcp-config.json` (the same location Copilot CLI
reads), or add a server through the guided MCP setup. Native (portable) files use
a top-level `mcpServers` object and `${NAME}` environment references; input
variables (`${input:…}`) are not supported there:

```json
{
  "mcpServers": {
    "mediascribe": {
      "type": "stdio",
      "command": "uv",
      "args": ["run", "--directory", "/path/to/mediascribe-mcp", "--extra", "mlx", "mediascribe", "serve"],
      "tools": ["*"]
    },
    "mediascribe-http": {
      "type": "http",
      "url": "https://mediascribe.example.com/mcp",
      "headers": { "Authorization": "Bearer ${MEDIASCRIBE_TOKEN}" },
      "tools": ["*"]
    }
  }
}
```

**Local harness only.** The older editor-managed `.vscode/mcp.json` and profile
`mcp.json` (top-level `servers`, with `inputs` for secrets) belong to the Local
harness, which is deprecated and due to be removed in February 2027. Servers that
use inputs are not forwarded to Copilot harness sessions:

```json
{
  "inputs": [
    { "type": "promptString", "id": "mediascribe-token", "description": "mediascribe token", "password": true }
  ],
  "servers": {
    "mediascribe": {
      "type": "http",
      "url": "https://mediascribe.example.com/mcp",
      "headers": { "Authorization": "Bearer ${input:mediascribe-token}" }
    }
  }
}
```

- **Prompts.** According to VS Code's MCP integration reference, the
  `/mcp.<server>.<prompt>` flow (here `/mcp.mediascribe.youtube_video`) applies
  only to Local harness sessions and is not exposed in Copilot sessions.
- **Not documented.** Tasks, the Skills extension and tool timeouts.
- **Secrets.** `${input:…}` in `headers` is documented for editor-managed
  (Local harness) files only; portable files use `${NAME}`.
- **Unverified.** Whether Ollama-provided models can call MCP tools in Copilot
  sessions.

## Unsloth Studio

In Chat, open the MCP menu, then **Add custom MCP**:

- **HTTP.** Set **URL** to `https://mediascribe.example.com/mcp` (or
  `http://127.0.0.1:8000/mcp`). Leave OAuth off. Under **Custom headers**, add
  `Authorization: Bearer <token>`. Click **Test connection**, then **Add server**.
  Keep both the server toggle and **Use MCP Servers** on.
- **stdio.** The **URL or executable** field also takes a local command: `uv`,
  with the arguments `run`, `--directory`, `/path/to/mediascribe-mcp`, `--extra`,
  `mlx`, `mediascribe`, `serve` in the **Arguments** rows. Local commands are
  turned off while Remote access or LAN access is on (or Studio was started with
  `--secure`). The recommended way around that is HTTP on `127.0.0.1`: run
  mediascribe over HTTP on the Studio machine and add `http://127.0.0.1:8000/mcp`
  (for stdio-only servers in general, the docs suggest an stdio-to-HTTP bridge such
  as `mcp-proxy`). The documented opt-in alternative is starting Studio with
  `UNSLOTH_STUDIO_ALLOW_STDIO_MCP=1 unsloth studio`; then anyone who can sign in to
  Studio over the network can run programs on your computer, so use it only with a
  strong password on trusted networks.
- **Docker.** If Studio runs in Docker, `127.0.0.1` is the container, not the host.
- **Models.** Use a model that is good at tool calling. MCP works with local GGUF
  and cloud provider models.
- **Not documented.** Prompts, resources, skills, Tasks and tool timeouts. Prefer
  `start_job`/`job_status` for Whisper runs.

---

## Sources

- Ollama integrations index: https://docs.ollama.com/llms.txt, and the per-harness pages https://docs.ollama.com/integrations/{claude-code,chatgpt,codex,hermes,hermes-desktop,openclaw,opencode,copilot-cli,oh-my-pi,droid,deepseek-harness,pi,pool,cline,cline-cli,vscode}.md
- Claude Code MCP: https://code.claude.com/docs/en/mcp
- Codex / ChatGPT MCP: https://learn.chatgpt.com/docs/extend/mcp?surface=cli (redirect target of https://developers.openai.com/codex/mcp). Skills: https://developers.openai.com/codex/skills
- Hermes Agent: https://github.com/NousResearch/hermes-agent/blob/main/website/docs/reference/mcp-config-reference.md, .../user-guide/features/mcp.md, .../user-guide/features/skills.md
- OpenClaw: https://docs.openclaw.ai/gateway/config-extensions, https://docs.openclaw.ai/cli/mcp/registry, https://docs.openclaw.ai/gateway/configuration, https://docs.openclaw.ai/tools/skills
- OpenCode: https://opencode.ai/docs/mcp-servers/, https://opencode.ai/docs/skills/
- GitHub Copilot CLI: https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers, https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/create-skills
- OMP: https://github.com/can1357/oh-my-pi/blob/main/docs/mcp-config.md, .../docs/mcp-runtime-lifecycle.md, .../docs/skills.md
- Factory Droid: https://docs.factory.com/cli/configuration/mcp, https://docs.factory.com/cli/configuration/skills
- DeepSeek Harness: https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md, .../docs/user/guide/mcp-memory.md, .../packages/skill/skill-filesystem/README.md
- Kimi Code CLI: https://www.kimi.com/code/docs/en/kimi-code-cli/customization/mcp.html, https://www.kimi.com/code/docs/en/kimi-code-cli/customization/skills.html
- Muse Code: https://dev.meta.ai/docs/muse-code/extending, https://meta-models.github.io/muse-code-sdk/next/guides/extend/mcp-servers/
- Pi: https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/mcp.md, .../docs/skills.md, .../docs/cli.md
- Pool: https://docs.poolside.ai/mcp-servers.md, https://docs.poolside.ai/skills.md
- Cline: https://docs.cline.bot/mcp/mcp-overview, https://docs.cline.bot/customization/skills
- Qwen Code: https://qwenlm.github.io/qwen-code-docs/en/developers/tools/mcp-server/, https://qwenlm.github.io/qwen-code-docs/en/users/features/skills/
- VS Code: https://code.visualstudio.com/docs/agents/reference/mcp-configuration, https://code.visualstudio.com/api/extension-guides/ai/mcp, https://code.visualstudio.com/docs/copilot/customization/mcp-servers
- Unsloth Studio: https://unsloth.ai/docs/basics/mcp
