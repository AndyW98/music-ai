# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

The project guidance lives in `AGENTS.md`, which other coding agents (such as
Codex) also read. Keep project instructions there.

@AGENTS.md

## Transcribing audio into Dorico

Use the `dorico-audio-transcription` skill in `.agents/skills/`; its
`Execution and debugging notes` section (and the transcription-run section of
`AGENTS.md`) lists the traps: use the Dorico Maestro MCP server (not
`dorico-mcp-server`) on Dorico 6.2, keep the venv on the real `C:\` path so the
launcher exe works, `write_score`/`import_musicxml` need a real `parts` array,
MusicXML imports land as a new flow behind the **Flow Import Options** dialog
(confirm with computer use), record `Version N` in Project Info, and keep all
run files under `runs/<name>/`.
