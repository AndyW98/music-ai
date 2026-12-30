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
run files in the recording's own `runs/<name>/` folder — one folder per
transcription, never two recordings in one folder. `/runs/` is git-ignored.

Long-term memory is the user's Obsidian `Memory` vault (read the recording's
note and `Transcription bugs and fixes.md` at the start of a run; append
verified results and verified bugs).

**One command runs the transcription loop:**
`.agents/skills/dorico-audio-transcription/scripts/transcribe.py <run>`. It
downloads and converts (`--url`), registers the Studio input and prints the
`input_id` for Unsloth Studio's HTDemucs `generate_audio(workflow="separate")`
(`--separate`), fetches and verifies the stems (`--fetch-stems`), then runs the
tempo/key analysis, Basic Pitch, a MusicXML draft, `compare.py render` and the
comparison, and writes `report.md`/`report.html` (`--report md|html|both`).
Stages are recorded in `<run>/run.json`; `--skip` and `--force` control them,
`--include`/`--exclude` select report sections. See
`.agents/skills/dorico-audio-transcription/references/headless-loop.md` and
`separation.md`.
