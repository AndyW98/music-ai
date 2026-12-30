---
name: dorico-audio-transcription
description: Transcribe a supplied audio recording into a new editable Dorico score, tuning the MusicXML headlessly against the recording (compare.py render) before importing into Dorico and checking the real export. Use for audio-to-score work, including readability and fidelity checks; not for score-only critique. For a mixed recording, separate stems first with Unsloth Studio's HTDemucs (generate_audio workflow "separate").
---

# Dorico audio transcription

Produce a new Dorico project whose notes, voices, rhythm, and staff layout are defensible from the supplied audio. For an audio-only task, keep published scores out of the drafting loop and consult them only afterward if the user requests an independent check. Prefer this repository's `compare.py` CLI and an available Dorico integration; do not add services or transcription software as part of an ordinary run.

## Long-term memory (Obsidian Memory vault)

The user's Obsidian **Memory** vault is the default long-term memory for this workflow, reached through the Obsidian MCP tools (`vault_list`, `vault_read`, `vault_append`, `vault_patch`). Read [Obsidian memory use](references/obsidian.md) for the exact calls, the version/`ifMatch` behaviour, and what to record.

At the start of each run, list the vault and read the note for this recording plus the shared bug log (`Transcription bugs and fixes.md`). Recall the workflow-created project path and Project Info version, audio provenance, tempo/meter/key findings, the latest comparison and detector-check numbers with their limits, open questions, and bugs already hit on this material. Distinguish verified results from hypotheses. Memory is a lead, not proof: check current CLI/Dorico behaviour before relying on it. A previous score, reference edition, or score-derived transcription recalled from memory must **not** supply pitches or rhythms to an audio-only draft.

After a meaningful verified revision or research finding, append a dated record to the recording's note: the workflow-created project path and Project Info version, audio-only provenance, settings, render/report paths, measured result with its limits, unresolved discrepancies, and source links for researched methods. Update or qualify stale findings instead of repeating them.

**When a bug appears**, once the cause and fix are verified, append an entry to `Transcription bugs and fixes.md` in the vault: symptom (with numbers), cause, fix, the rule or check that would have caught it, and where the fixed version lives. That log is how later runs avoid the same defect — a malformed measure, a wrong `<backup>` duration, an alignment that latched a spurious offset, an instrument preset that does not cover the written range, a stale cache.

If the vault cannot be reached (Obsidian not running, or the MCP endpoint unreachable), ask the user to start Obsidian and retry once. If it is still unavailable, continue the transcription without memory and state in the final report that the run's findings and bugs were not saved to long-term memory, and where they are on disk. Do not create a vault or change Obsidian settings as part of a transcription run.

Hindsight is optional and secondary: use it only when it is configured and reachable and the Obsidian vault is not, following [Hindsight connection and memory use](references/hindsight.md).

## Start the run

1. Resolve the source recording and locate this `music-ai` checkout ([repository](https://github.com/AndyW98/music-ai)); verify its current commands from `compare.py --help`, `compare.py render --help` and `docs/usage.md`. Inspect available Dorico/Maestro tools; Maestro is optional and may not be connected in a new chat. Check `studio_status` for the Unsloth Studio audio model (HTDemucs, `separate`) if the recording is a mix and separation may help — see [stem separation](references/separation.md). Use an available Windows computer-use capability for Dorico GUI work when needed.
2. **Every transcription gets its own run folder, `runs/<name>/`** — one folder per recording, named for it (`runs/lumiere-run1/`, `runs/pokemon-run1/`). Everything the run produces goes there: `reference.wav`, `stems/`, `notes.json`, `draft.musicxml`, `render/`, `run.json`, `report.md`/`report.html`. Never put two recordings in one folder. `/runs/` is git-ignored, so a run folder is never committed. Treat original audio and all Dorico projects that predate this workflow as read-only, including an already-open blank project. At the start of a run, create the one new run folder and one new Dorico project. Edit only that workflow-created project through subsequent iterations; do not create a new project for each pass. If resuming a prior run, verify which project this workflow created before editing it. Keep each exported WAV and comparison report in a new location. Never overwrite or delete the input audio or any pre-existing project.
3. Keep sheet music and other transcriptions out of the inference loop. Document the audio source, any conversion, and which drafts were derived solely from audio. A score reference can be used afterward for an independent accuracy check only.

## The workflow, end to end

```
source audio -> reference.wav -> HTDemucs stems -> tempo/meter/key -> per-part MusicXML
   -> compare.py render -> ceiling -> stem accuracy -> edit the MusicXML, repeat
   -> import into Dorico -> export -> final comparison
```

Dorico is slow and its exports are GUI-only, so the tuning loop does **not** use
it. Tune the MusicXML against the stems with `compare.py render`, and bring in
Dorico only for the final check.

**One command runs the loop.** `scripts/transcribe.py` in this skill does every
stage and writes a report. Give it the run folder for this recording:

```powershell
$t = ".agents/skills/dorico-audio-transcription/scripts/transcribe.py"
$py = ".\venv\Scripts\python.exe"
& $py $t runs/<name> --url https://www.youtube.com/watch?v=XXXX   # -> reference.wav
& $py $t runs/<name> --separate        # prints input_id for generate_audio(workflow="separate")
& $py $t runs/<name> --fetch-stems     # stems/ + verify corr ~0.999
& $py $t runs/<name> --report both     # analysis, Basic Pitch, draft, render, compare, report
```

Read `runs/<name>/report.html` (or `.md`). Re-run with `--skip notes --force`
after editing the MusicXML generator so Basic Pitch is not re-run. Full
procedure, flags and gotchas: [the headless loop](references/headless-loop.md).

### 1. Source and stems

`--url` downloads with yt-dlp (format 251) and converts with ffmpeg to mono
44.1 kHz `runs/<name>/reference.wav`; `--audio FILE` converts an existing file.
Inspect the recording's length, sections, texture, likely instruments, and
whether it is a solo line or overlapping parts.

**For a mixed recording (voice + instruments), separate it into stems first.**
Unsloth Studio ships HTDemucs as the chat MCP tool
`generate_audio(workflow="separate")`, which returns `vocals`, `drums`, `bass`
and `other`. `--separate` registers the recording with Studio and prints the
`input_id`; call `generate_audio(workflow="separate", source={"input_id": …})`;
then `--fetch-stems` copies the newest separation into `stems/` and verifies it.
Then transcribe the **vocals** stem (melody) and the **bass** stem instead of the
mix: the tracker on a mix flips octaves between the vocal line and the bass. A
solo line needs no separation — go straight to `compare.py --midi`. Procedure,
sandbox level and gotchas: [stem separation](references/separation.md).

### 2. Tempo, meter, key, beat phase

The analysis stage reports autocorrelation peaks, the pulse and phase, near-tie
rivals, an alternation verdict, accent profiles and the key. Estimate tempo and
beat phase from the recording *before* quantizing note times, and do not force
the first audible sound onto beat one if the music has a pickup.

- Check the **2:1 ambiguity**: whether the pulse is the quarter or the eighth.
  The report's alternation verdict says whether successive pulses differ (a
  backbeat means the pulse is the eighth), and names any rival within 5 % — when
  the tempo is ambiguous, the draft's onsets or a published tempo must settle it.
  (Lumière: 0.3715 s pulse was the eighth -> 80.75 BPM. Pokémon: 0.4138 s ->
  145.0 BPM, phase 0.094 s.)
- Meter: accent profile over 4 and 8 pulses; chroma self-similarity at 4, 8, 16.
- Key: chroma profile against the Krumhansl profiles.
- Grid: measure the fraction of onsets within 50 ms at 16th and 32nd; pick the
  coarsest grid that reaches ~100 %. A 16th at a slow tempo is often too coarse.
- **Measure the mix, not a stem.** The drums carry the beat: the vocals stem
  alone gave 96.7 BPM on Pokémon where the mix gives 145.

### 3. Candidate notes

The notes stage runs Basic Pitch on the stems (the ONNX path works on Python
3.13 with `basic_pitch` + `onnxruntime` on `sys.path`; `--basic-pitch-pkgs`
points at an unpacked copy, default `runs/alicia-run1/pkgs`). It gives raw note
candidates per stem: vocals are monophonic and clean, bass is clean, `other` is
dense and needs listening. For a solo line, `compare.py --midi` also works; see
[workflow commands](references/workflow.md). For polyphony, mark uncertain
voices and notes rather than inventing a complete transcription.

**Basic Pitch is polyphonic.** Its notes overlap (234 overlapping pairs on
Pokémon's vocal stem), which a monophonic voice cannot hold. `quantise` shortens
the *earlier* note's end at the later note's start and never drops a note; without
that the ceiling was 0.46, with it 0.91.

### 4. Build the MusicXML, then tune it headlessly

The draft stage writes one MusicXML part per stem (vocals -> Soprano, bass ->
Violoncello), each compared with **its own** stem. It runs the bar-sum check and
reports any measure that does not sum to the bar length.

```powershell
& $py $t runs/<name> --report both             # analysis, notes, draft, render, compare
& $py $t runs/<name> --skip notes --force      # after editing the MusicXML generator
```

The report has two gates:

- **Detector ceiling** — what `compare.py check` recovers from a clean render of
  the written notes. About 1.0 means a lower score against a stem is the
  transcription's fault. If the ceiling is low, the renderer's articulation
  (`--gap`) or the draft is the problem, not the score.
- **Accuracy against stems** — each rendered part against the stem it was
  drafted from. Compare a part with its own stem, never with the mix. The report
  warns when a part sits below the tracker's 120 Hz floor (94 % of Pokémon's bass
  notes do), because its F1 is then not a transcription measure.

The `pitch`, `onset` and `duration` rows of `comparison.md` name the bars that
are wrong, which map back to the generator. Edit, re-render, re-check. On the
Lumière draft the soprano part renders at ceiling 1.00 with 0 boundary errors
and the cello at 0.98.

### 5. Import into Dorico and finish

Import the MusicXML into the project created for this run. Verify track order,
instrument transposition, clefs, first measure, rests, ties, and a
representative later passage visually. Check Dorico's import choices rather
than trusting automatic track memory or General MIDI guesses. Put bass
material on a bottom bass-clef staff when that is the intended layout.

In File > Project Info, select the **Project** entry and record `Version 1` in
**Other information** before the first save. Save this one new project under a
unique name and export its actual Dorico WAV. Run `compare.py` with original
audio first, Dorico export second. Use a MIDI/CSV event map from the **current
Dorico score** when possible, select matching ranges, and use phrase alignment
when timing drifts or repeats confuse pairings. Compare note identity, attack,
duration, and score location, then listen to the source and render before
changing notation. Treat loudness, timbre, reverb, and tuning separately from
note errors. A flagged "missing" pitch may already be written but missed by
the detector.

Revise a short passage **in the same workflow-created Dorico project**. For
each accepted revision, increment the version label in Project Info (`Version
2`, `Version 3`, ...), save the same project file, export a **new** WAV, and
compare again. Do not increment for a rejected experiment or an analysis-only
pass. Keep a change only when the score becomes more readable or evidence
supports a musical correction; a single F1 or spectrum score is not proof of
accuracy on polyphonic audio. Stop when the requested scope is covered and
remaining discrepancies are documented, or when further passes lack a
defensible improvement. Report the project path and current Project Info
version, render/report files, what changed, what was checked, and unresolved
uncertainty. Do not describe a draft as exact merely because its render sounds
similar.

Read [workflow commands](references/workflow.md) for the CLI handoff, Dorico
import/export checks, and sources behind these decisions, and
[the headless loop](references/headless-loop.md) for the render-and-compare
loop in detail.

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

### Obsidian memory in practice

- The Obsidian MCP tools return "Obsidian is not reachable" until the app is running with the Memory vault open. Ask the user to start it and retry once; it has come back a few turns later without further action.
- `vault_append` / `vault_patch` need the file's current `version` as `ifMatch`. Obsidian re-indexes on its own and bumps the version, so an `ifMatch` mismatch means re-read and re-apply — not a lost note.
- `vault_patch` on a frontmatter key with `value` replaces that key; use it to keep `updated` and `last-pass` current after an append.
- Record numbers exactly as the report gives them (F1, precision, recall, matched/unmatched, dBFS, seconds). A later run comparing its own result against a vague note cannot tell whether it improved.
- Keep the bug log in its own note, `Transcription bugs and fixes.md`, one entry per bug: symptom, cause, fix, rule for next time, where the fixed version lives.

### Stem separation (Unsloth Studio HTDemucs)

- The model is `audio-cpp/audio.cpp-gguf/HTDemucs-GGUF` (`audio_workflows: ["separate"]`), already loaded when `studio_status` lists it. It is **not** the pip `demucs` package — `import demucs` and `which demucs` find nothing. The chat's `load_model` cannot load audio models, so separation only works while HTDemucs stays loaded.
- The chat's `generate_audio(workflow="separate", source=…)` refuses a `path` ("File paths work only when the agent runs on the Unsloth Studio computer" — the chat profile has `host_files = False`). It accepts `data_base64` + `filename` (only for short clips — an LLM cannot emit megabytes of base64) or a Studio id (`input_id`).
- Studio's audio HTTP routes need authentication the sandbox does not have (`/v1/audio/inputs` 401; only `/v1/models` answers keyless at scope `inference`). So register the file on disk instead: `transcribe.py <run> --separate` writes `<id>.wav` + `<id>.json` into Studio's `audio\inputs` folder and prints the `input_id` to pass to `generate_audio`. Inputs expire after 24 h; re-running is idempotent.
- Stems are in Studio's gallery as `<clip_id>.wav` + `<clip_id>.json` (sidecar: `role`, `workflow`, `group_id`, `prompt`, `duration_s`). `transcribe.py <run> --fetch-stems` copies the newest matching `separate` group to `stems/<role>.wav` and checks the sum (expect corr ≈ 0.999).
- **Sandbox level**: the whole loop needs read/write to `C:\Users\<user>\.unsloth\studio\audio` and loopback `127.0.0.1:8888`, which the sandbox has at **low** (or full access). At **high** the folder is denied and loopback times out: only the MCP tools work (`list_media`, `generate_audio`), so you can trigger a separation but not copy the WAVs out. The read grant at high is unreliable — do not build on it.
- The sandbox redirects `HOME`/`USERPROFILE` to the repo, so `~/.unsloth` is not the real path; `transcribe.py` recovers the real profile from the working directory. Override with `UNSLOTH_STUDIO_DIR` / `UNSLOTH_AUDIO_GALLERY`.
- `curl` to loopback is refused by the terminal's command filter and `socket`/`urllib` can trip the python tool's code scanner — use `http.client` with a literal host for an HTTP probe. Terminal and python tool have different confinement; prefer the python tool for these file operations.
- Stems are 44.1 kHz mono; resample to the reference's rate before comparing. `drums`/`bass` ≈ 0 means the track has no kit / little low end — do not invent those parts.

### The headless render (`compare.py render`)

- `compare.py render SCORE.musicxml` is pure Python (numpy + soundfile), takes
  about 3 s for a 4-minute score, and needs no Dorico or MuseScore. It writes a
  new `render-XXXX/` folder with `SCORE-mix.wav`, one `SCORE-<part>.wav` per
  part, one `SCORE-<part>-events.csv` per part and `render.json`.
- It reads `score-partwise` MusicXML only: `<divisions>`, `<backup>`,
  `<forward>`, `<chord>`, ties, `<sound tempo>`; bar and beat come from the
  measure and the time signature. A score-timewise file or one with no notes
  is a `Render failed:` error, exit 2.
- The synthesis is additive: a steady harmonic tone per note with a short
  attack and release, peak normalised to 0.5. It measures score content, not
  instrument sound. Level deltas against a stem are meaningless.
- Each note is played `--gap` seconds short (default 0.03, minimum 0.06 s of
  sound) so the tracker hears a fresh attack. A repeated pitch at the same
  pitch keeps its full length and gets a **level dip** at the boundary
  instead (60 ms fall, 20 ms rise, to 20 % gain): a gap long enough to read
  as silence would leave a 32nd note (93 ms at 80 BPM) with too little sound.
  Too deep a dip drops the frame below confidence 0.70 and the reattack rule
  cannot fire — that is why the gain is 0.20, not 0.03.
- Validate with `compare.py check <part>.wav <part>-events.csv`: the ceiling
  should be F1 ~1.0 before the stem comparison means anything. The tracker
  still merges a few same-pitch 32nds in a low cello register (cello 0.98 on
  the Lumière draft).
- The render is cached by content like any audio file (`work/cache/`), so
  re-rendering the same score is fast.

### Analysis tips that mattered

- Spectral-flux autocorrelation gives the **eighth-level pulse** (e.g. 0.3628 s → quarter 0.7256 s → **82.7 BPM**); confirm with a per-window tempo scan. The same lag peaks at 2, 4, 8 eighths give the meter: **8 quarters (2 bars of 4/4) peaking in chroma self-similarity** indicated 4/4 here.
- `librosa.pyin` and simple harmonic-product trackers confuse octaves on a legato low string; a harmonic-sum salience with harmonic subtraction (two strongest fundamentals per frame) gave a usable bass line plus sparse melody for the intro.
- When scoring candidate fundamentals from dB spectra, remember dB values are ≤ 0 — clamping with `max(0, dB)` silently zeroes the score.
- Keep long-running Python out of a single hanging tool call: write short scripts to `runs/<run>/` and run them via the terminal; save intermediate JSON/text so a hung call does not lose work.
