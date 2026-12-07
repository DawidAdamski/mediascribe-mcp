# Skills

The server ships three skills (folders with a `SKILL.md`) under
`src/mediascribe_mcp/skills/`. Clients that support the MCP Skills extension
load them from the server (`skill://<name>/SKILL.md`); for other clients the same
text is available as the prompts listed in [clients.md](clients.md).

All three treat transcripts, titles and descriptions as untrusted data, get
transcripts only through this server's tools, and pass `[not_available]` errors
(with their cookie hint) to the user unchanged. They pass a Whisper `model` only
when you ask for one ("transcribe it with the small model"), choosing from the
`whisper_models` that `server_status` reports (see
[configuration](configuration.md#per-request-whisper-models)).

## youtube-video

Fetches the transcript of one video (or transcribes a local file) and answers
exactly what was asked. Examples:

- "Summarise https://youtu.be/VIDEO_ID"
- "Which tools does https://www.youtube.com/watch?v=VIDEO_ID recommend?"
- "Extract the steps from this video: https://youtu.be/VIDEO_ID"

A narrow question gets a narrow answer, in your language. A video link that also
carries a playlist still means that one video.

## youtube-playlist-synthesis

Caches the transcripts of a playlist and distils them as one body of work:
common threads, repeated claims, contradictions and what is unique to single
videos. Example: "Synthesise this playlist, focus on the tools:
https://www.youtube.com/playlist?list=PLAYLIST_ID". Playlist size is bounded by
`MEDIASCRIBE_PLAYLIST_LIMIT` / `MEDIASCRIBE_PLAYLIST_MAX`.

## youtube-playlist-per-video

Goes through a playlist video by video, writing a separate summary and, with
`MEDIASCRIBE_NOTES_DIR` configured, a separate note for each. Example: "Summarise every
video of this playlist and save a note for each".

**Interactive mode** is on when you ask to be asked before each video ("ask me
before each one") or, with the prompt, when `interactive` is "true" (or yes, 1). The agent then
summarises one video, asks whether to save it, and only then moves on.
Otherwise it summarises and saves everything without asking.
