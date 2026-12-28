# Dorico audio transcription skill

The [repository skill](https://github.com/AndyW98/music-ai/tree/main/.agents/skills/dorico-audio-transcription) guides an agent from a source recording to a new editable Dorico project. It estimates tempo, meter, and beat phase before notation, exports the actual Dorico audio, uses this repository's comparison report to review specific discrepancies, and revises the same project across versions. It keeps the original audio and any pre-existing Dorico project unchanged.

For the complete [ChatGPT desktop setup on Windows](https://github.com/AndyW98/music-ai#audio-to-dorico-skill-in-chatgpt-desktop-windows), including Dorico Maestro MCP configuration, see the README.

## Use it

1. Clone the repository and open it as a local project in **Codex** in the ChatGPT desktop app. The `.agents/skills` folder is discovered from the project. Alternatively, install this skill from the GitHub repository path with `$skill-installer` for use in another project; keep a checkout of this repository available for `compare.py`.
2. Supply the audio recording and ask to use `$dorico-audio-transcription`. Describe the intended instrument or parts if you know them and say whether published sheet music may be consulted. For an audio-only accuracy test, keep sheet music out of the drafting loop.
3. Review the score and reports after each phrase. The CLI tracks one dominant pitch at a time, so overlapping parts need independent listening and careful assignment. A high similarity score alone cannot establish a correct transcription.

The skill keeps long-term memory in the user's Obsidian **Memory** vault through the Obsidian MCP tools: it recalls a recording's prior project, version and findings at the start of a run, and records verified bugs in a `Transcription bugs and fixes.md` note so later runs avoid them. Hindsight is optional and secondary; without either memory the run continues and says its findings were not saved.

For a **mixed recording** (voice plus instruments) the skill separates stems first: Unsloth Studio's HTDemucs is exposed as the chat MCP tool `generate_audio(workflow="separate")` and returns `vocals`, `drums`, `bass` and `other`. The whole loop is one command, `scripts/transcribe.py <run>`: `--url` downloads and converts, `--separate` registers the Studio input and prints the `input_id`, `--fetch-stems` copies and verifies the stems, and the remaining stages run the analysis, Basic Pitch, a MusicXML draft, `compare.py render` and the comparison and write `report.md`/`report.html`. The full loop needs sandbox level **low** (or full access); the procedure and its gotchas are in `references/separation.md` and `references/headless-loop.md`.

## The headless loop

The skill tunes the MusicXML **before** Dorico: `compare.py render` synthesizes a score to WAV without Dorico (about 3 s for a four-minute score), `compare.py check` gives the detector ceiling on that render, and `compare.py` compares each rendered part with its own stem. Only when the score is close does the MusicXML go into Dorico for the final export and comparison. `scripts/transcribe.py` runs all of that in one command and writes a Markdown or HTML report. The full procedure is in the skill's `references/headless-loop.md`, and the commands are in [Run a comparison](usage.md#tune-a-score-without-dorico).

Every transcription gets its own run folder, `runs/<name>/`, holding everything that run produces (`reference.wav`, `stems/`, `notes.json`, `draft.musicxml`, `render/`, `run.json`, `report.md`/`report.html`). One folder per recording, never two in one folder. `/runs/` is git-ignored, so nothing in a run folder is committed.

Dorico Maestro supplies optional MCP controls for Dorico; this repository supplies the comparison CLI and skill instructions. Voice can start or steer a Codex task in the desktop app when available for your account, but the local skill and MCP connection must be usable by that Codex task.
