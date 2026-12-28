---
name: dorico-audio-transcription
description: Transcribe a supplied audio recording into a new editable Dorico score, then iteratively compare Dorico exports with the recording using the local music-ai tool. Use for audio-to-score work, including readability and fidelity checks; not for score-only critique.
---

# Dorico audio transcription

Produce a new Dorico project whose notes, voices, rhythm, and staff layout are defensible from the supplied audio. For an audio-only task, keep published scores out of the drafting loop and consult them only afterward if the user requests an independent check. Prefer this repository's `compare.py` CLI and an available Dorico integration; do not add services or transcription software as part of an ordinary run.

## Hindsight long-term memory

Use Hindsight by default when it is configured and reachable. At the start of each run, check for Hindsight MCP `recall`/`retain` tools. If they are not exposed, check a configured endpoint through an available MCP client. Use the configured music bank; the original setup used case-sensitive `Music`. Read [Hindsight connection and memory use](references/hindsight.md) when the tools are absent or when recording a new finding.

Recall relevant project preferences, current workflow state, prior failure modes, and transcription-method references before planning a pass. Query for the recording or texture at hand, and distinguish verified past results from hypotheses. Memory is a lead for research, not proof: check current CLI/Dorico behavior and authoritative source links before relying on it. A previous score, reference edition, or score-derived transcription recalled from memory must **not** supply pitches or rhythms to an audio-only draft.

After a meaningful verified revision or research finding, retain a concise record in the configured music bank: the workflow-created project path and Project Info version, audio-only provenance, settings, render/report paths, measured result with its limits, unresolved discrepancies, and source links for researched methods. Update or qualify stale findings instead of repeating unverified claims. If Hindsight cannot be reached, continue the transcription and state that the run's new findings were not saved to long-term memory. Do not install or reconfigure Hindsight as part of a transcription run.

## Start the run

1. Resolve the source recording and locate this `music-ai` checkout ([repository](https://github.com/AndyW98/music-ai)); verify its current commands from `compare.py --help` and `docs/usage.md`. Inspect available Dorico/Maestro tools; Maestro is optional and may not be connected in a new chat. Use an available Windows computer-use capability for Dorico GUI work when needed.
2. Treat original audio and all Dorico projects that predate this workflow as read-only, including an already-open blank project. At the start of a run, create one new run folder and one new Dorico project. Edit only that workflow-created project through subsequent iterations; do not create a new project for each pass. If resuming a prior run, verify which project this workflow created before editing it. Keep each exported WAV and comparison report in a new location. Never overwrite or delete the input audio or any pre-existing project.
3. Keep sheet music and other transcriptions out of the inference loop. Document the audio source, any conversion, and which drafts were derived solely from audio. A score reference can be used afterward for an independent accuracy check only.

## Build a musically readable first draft

Inspect the recording's length, sections, texture, likely instruments, and whether it is a solo line or overlapping parts. The current `compare.py` pitch tracker follows one dominant pitch at a time; a multi-part score requires additional careful listening and available local analysis. Do not claim that the CLI alone separated instruments.

Estimate tempo, beat phase/downbeat, meter, pickups, and repetitions from the recording *before* quantizing note times. Compare plausible half/double-time interpretations; do not force the first audible sound onto beat one if the music has a pickup. Keep expressive timing separate from the notated grid. For a solo line, `compare.py` can generate a provisional MIDI from the recording; see [workflow commands](references/workflow.md). For polyphony, mark uncertain voices and notes rather than inventing a complete transcription.

Import into the project created for this run. Verify track order, instrument transposition, clefs, first measure, rests, ties, and a representative later passage visually. Check Dorico's import choices rather than trusting automatic track memory or General MIDI guesses. Put bass material on a bottom bass-clef staff when that is the intended layout.

## Render, compare, revise

In File > Project Info, select the **Project** entry and record `Version 1` in **Other information** before the first save. Dorico does not provide a dedicated automatically incrementing version field. Save this one new project under a unique name and export its actual Dorico WAV. Run `compare.py` with original audio first, Dorico export second. Use a MIDI/CSV event map from the **current Dorico score** when possible, select matching ranges, and use phrase alignment when timing drifts or repeats confuse pairings. Read `comparison.md` first; inspect JSON and level-matched excerpts only for specific discrepancies. Compare note identity, attack, duration, and score location, then listen to the source and render before changing notation. Treat loudness, timbre, reverb, and tuning separately from note errors. A flagged "missing" pitch may already be written but missed by the detector.

Revise a short passage **in the same workflow-created Dorico project**. For each accepted revision, increment the version label in Project Info (`Version 2`, `Version 3`, ...), save the same project file, export a **new** WAV, and compare again. Do not increment for a rejected experiment or an analysis-only pass. Keep a change only when the score becomes more readable or evidence supports a musical correction; a single F1 or spectrum score is not proof of accuracy on polyphonic audio. Stop when the requested scope is covered and remaining discrepancies are documented, or when further passes lack a defensible improvement. Report the project path and current Project Info version, render/report files, what changed, what was checked, and unresolved uncertainty. Do not describe a draft as exact merely because its render sounds similar.

Read [workflow commands](references/workflow.md) for the CLI handoff, Dorico import/export checks, and sources behind these decisions.

## Execution and debugging notes

These are hard-won from a real run (Windows 11, Dorico Pro 6.2.50, Unsloth Studio host). Follow them before improvising.

### Connecting to Dorico (MCP)

- **Use Dorico Maestro** (`romanstark/dorico-maestro`) on Dorico 6.2. The older `happycastle114/dorico-mcp-server` answers "Could not find Dorico" against 6.2 (it dials `localhost`, which resolves to IPv6 `::1` while Dorico listens on IPv4 only, and its handshake is known to fail on 6.2). Maestro dials `127.0.0.1:4560` explicitly and works.
- Remote Control must be enabled in Dorico **Preferences → Remote** (port 4560), and a project must be open (the listener starts with a document, not just the Hub).
- **Do not diagnose the connection from inside the agent sandbox.** Its loopback is isolated: `127.0.0.1:4560` times out there even when Dorico is listening. Verify with the MCP tool itself (`connect_to_dorico`), not with a socket probe.
- Install Maestro without `git clone` (Git's MSYS layer can fail in a sandbox): `uv pip install --python <venv>\Scripts\python.exe https://github.com/romanstark/dorico-maestro/archive/refs/heads/main.tar.gz`. It also runs as `python -m dorico_maestro.server`.
- **Launcher `.exe` shebang trap.** `uv` writes the venv's absolute path into the launcher's embedded `__main__.py`. If the venv was created while the repo was addressed through a mapped drive or sandbox path (e.g. `Z:`), the launcher fails on the host with `error: uv trampoline failed to canonicalize script path` and Studio reports `Connection closed`. Fix by reinstalling with the real `C:\...` path so `uv` regenerates the launcher; verify with `zipfile` that the shebang line starts `#!C:\...`. **Never hand-patch the launcher exe** — it produces "This app can't run on your PC".
- **Session token.** Maestro saves `%APPDATA%\dorico-maestro\session_token.json` after the one-time Dorico approval prompt. If the agent sandbox redirects `APPDATA` into the repo, copy that file to the real `C:\Users\<user>\AppData\Roaming\dorico-maestro\session_token.json` so Studio's process finds it.
- Studio caches a failed connector probe for ~60 s. After fixing the server, either click **refresh / Test connection** in the MCP dialog or send one more message; the tools appear on the next turn.
- If a tool call returns "Unsloth did not run this call because an identical one had already completed", it was deduplicated — change the call or the state, do not resend it verbatim.

### Getting a draft into Dorico

- `write_score` / `import_musicxml` take a real `parts` array (at least one part). A score object with placeholder keys or no `parts` fails with `parts: at least one part is required`. The minimum that works: `{"parts":[{"name":"Piano","events":[{"pitch":"B2","duration":"whole"}]}]}`.
- For a full-length draft, **generate MusicXML on disk** (a script that writes `<score-partwise>` with `<staves>2</staves>`, treble staff 1 / bass staff 2, `<backup>` between voices, `<divisions>4</divisions>`) and call `import_musicxml(path)`. It is far more reliable than a giant inline score object.
- The MusicXML path **creates a new flow** and raises Dorico's **Flow Import Options** dialog, which needs GUI confirmation (computer use: click **OK**). Then the new flow is appended in the flows panel — open it by double-clicking its tile (scroll the panel if it is off to the right). Check `manage_flows(action="list")` before and after.
- Renaming flows and other Setup-mode commands can return `kCommandNotAllowed` until the window is actually in Setup mode and focused; bring Dorico to the front first.
- After import, verify on screen (zoom the score region) and with `read_project_info` on the saved file.

### Version label and saving

- `Ctrl+I` opens **Project Info**; select the **Project** entry, click **Other information**, replace the text with `Version N`, click **Apply**, then **Close**.
- The MCP `save` call can be deduplicated if identical to the previous one — after changing Project Info, call `save` again and confirm the on-disk `other_info` with `read_project_info`.

### Analysis tips that mattered

- Spectral-flux autocorrelation gives the **eighth-level pulse** (e.g. 0.3628 s → quarter 0.7256 s → **82.7 BPM**); confirm with a per-window tempo scan. The same lag peaks at 2, 4, 8 eighths give the meter: **8 quarters (2 bars of 4/4) peaking in chroma self-similarity** indicated 4/4 here.
- `librosa.pyin` and simple harmonic-product trackers confuse octaves on a legato low string; a harmonic-sum salience with harmonic subtraction (two strongest fundamentals per frame) gave a usable bass line plus sparse melody for the intro.
- When scoring candidate fundamentals from dB spectra, remember dB values are ≤ 0 — clamping with `max(0, dB)` silently zeroes the score.
- Keep long-running Python out of a single hanging tool call: write short scripts to `runs/<run>/` and run them via the terminal; save intermediate JSON/text so a hung call does not lose work.
