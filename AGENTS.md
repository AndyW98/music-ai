# AGENTS.md

Guidance for coding agents working in this repository.

## What this is

Dorico Audio Compare is a single-file Python CLI (`compare.py`). It compares a
solo reference recording with an audio export from Dorico (WAV, FLAC or OGG)
and reports per-note pitch (cents), attack offset (ms), duration (ms) and
RMS-adjusted level (dB), plus a mir_eval note match score. It also writes
loudness-matched listening copies, optional per-event excerpts and, with
`--midi`, the reference's notes as MIDI. An optional event map (CSV or MIDI)
traces events to bar, beat, part and voice, and `compare.py check` scores the
detector on a render with known notes. `compare.py render SCORE.musicxml`
synthesizes a MusicXML score to WAV without Dorico, so a transcription can be
tuned headlessly. Dependencies: NumPy, SciPy, soundfile, pyloudnorm, mir_eval and
pretty_midi; prefer these established libraries over new hand-written code.
Dorico is not required. Windows is the main target platform. Python 3.12 is
the minimum supported version.

## Commands

Windows (as in the README):

```powershell
uv venv .venv
uv pip install --python .venv\Scripts\python.exe -r requirements-dev.txt
.\.venv\Scripts\python.exe compare.py reference.wav dorico-export.wav --reference-end 8 --render-end 10
```

Tests (`pytest.ini` puts the repo root on `sys.path` and sets `testpaths = tests`):

```bash
python -m pytest                                              # whole suite
python -m pytest tests/test_compare.py::TestAlign             # one class
python -m pytest tests/test_compare.py::TestCompare::test_measurements  # one test
python -m pytest -k cache                                     # by keyword
```

Demo audio with known differences, for manual runs:

```bash
python tests/sample_audio.py samples
python compare.py samples/reference.wav samples/render.wav
```

Docs site (Zensical 0.1.3, which needs Python 3.11 or later; config in `zensical.toml`, pages in `docs/`):

```bash
pip install zensical==0.1.3
zensical build --clean --strict   # what CI runs; warnings fail the build
zensical serve                    # local preview on localhost:8000
```

There is no linter or formatter configured.

## Architecture

`compare.py` is a linear pipeline. Each input file goes through
`read_audio` → `track` → `segment`, all wrapped by `analyze`. Then the two
note lists go through `align` → `compare` → `markdown`, and `main` writes the
outputs.

- **`track`** is a YIN-style pitch tracker: 10 ms hop, 40 ms window, about
  120–2400 Hz. It returns frames `[time_s, pitch|None, confidence, rms]`.
  Times are absolute seconds in the file, not relative to the selected range.
- **`segment`** splits notes on unpitched frames or a jump of more than 65 cents.
  It bridges up to 3 audible unpitched frames (confidence > 0) at the same
  pitch, and splits stable notes at `reattacks` (RMS dip and rise of 6 dB or
  more at confidence 0.85 or more). Notes shorter than 55 ms are kept as
  `candidates`, not notes. Each `Note` has `start_reason` and `gaps`. Pitches
  are fractional MIDI numbers (A4 = 69).
- **`read_audio`** uses soundfile (libsndfile) and raises `ValueError` for
  unreadable files, so the CLI reports them as `Comparison failed`.
- **`analyze`** caches its result as JSON in `work/cache/`. The cache key is a
  SHA-256 of `"{CACHE_VERSION}:{start}:{end}"` plus the file's bytes. **Bump
  `CACHE_VERSION` whenever you change `read_audio`, `track`, `segment` or the
  cached data's shape.** Otherwise stale cache entries will be returned silently. Cache files
  are written with exclusive create (`"x"`), and a corrupt entry is recomputed
  rather than trusted.
- **`align`** is an edit-distance dynamic program. A pair is free within 35
  cents, rising to a cost of 1.75, plus up to 0.35 for a duration ratio.
  Pairs more than 300 cents apart are excluded. Skipping a note costs 1.
  Unmatched notes become `None` on one side.
- **`align_phrases`** (with `--align phrase`) votes an overall offset
  (`vote_offset`), aligns within `--max-drift` (default 1 s) of it, fits a
  `TimeMap` (leave-one-out Theil–Sen over anchors within 2 s, outliers over
  0.25 s dropped) and re-aligns allowing only pairs within 0.25 s of the map.
  Rows keep `onset_ms` unwarped and add `warped_onset_ms` and `local_offset_s`.
- **`diagnostics`** keeps the strict F1 and adds tuning (median cents),
  per-dimension stats, per-note `causes` and F1 with tuning and drift removed.
- **`compare`** reports all deltas as *render minus reference*. Timing subtracts
  one constant offset: the first aligned pair within 60 cents, or the median of
  the anchor cluster when at least half the anchors agree within 0.25 s of it
  (phrase alignment keeps the first pair).
  Levels add the gain that matches the two clips' overall RMS. The `review`
  flag is heuristic: a neighbouring note at the same pitch, 60 cents or more,
  or confidence below 0.85. `note_scores` adds mir_eval precision, recall and
  F1 (onset ±50 ms, pitch ±50 cents, then also offsets within 20%) after
  removing the same constant offset.
- **`read_event_map`** reads `--event-map` (CSV with `time_s` and `pitch`,
  optional `duration_s`, `bar`, `beat`, `part`, `voice`; or MIDI via
  pretty_midi). **`match_written`** pairs render notes with written events
  using `mir_eval.transcription.match_notes` (onset ±100 ms, pitch ±50 cents,
  no offsets). **`trace`** attaches `written`/`written_status` to each row,
  searches for written-but-undetected render notes between neighbouring
  render detections and inserts `undetected written event` rows.
  **`check_detector`** reports missed, merged, extra, split and boundary
  (onset > 30 ms or end > 100 ms) issues. `compare.py check RENDER EVENTS`
  (`check_main`) runs it without a reference.
- **`musicxml_parts` / `synthesize` / `render_score`** (and `compare.py render
  SCORE.musicxml`, `render_main`) turn a `score-partwise` MusicXML file into
  WAV without Dorico: additive tones, one WAV and one events CSV per part, a
  mix and `render.json` under `outputs/render-*/`. Notes are played
  `--gap` short (default 30 ms, min 60 ms of sound); a repeated pitch keeps its
  length and gets a level dip (60 ms fall, 20 ms rise, to 20 % gain) that the
  tracker's reattacks rule splits. Peaks normalise to 0.5, so level deltas are
  meaningless. The `check` ceiling on a rendered part should be about 1.0
  before its score against the recording means anything. A measure whose
  voices do not sum to the bar length prints a warning and is listed in
  `render.json` under `measure_problems`; it shifts every later note, so fix
  it before reading a report.
- **`flag_pitches`** adds `pitch_flags` (octave_leap, octave_counterpart,
  octave_written, instrument_range, tracker_limit) with evidence. It only
  flags rows; it never removes notes. `--instrument-range LOW HIGH` sets the range.
- `--midi` also writes `notation-handoff.json`: `--midi-tempo`, `--midi-meter`
  and `--midi-quantize` choices, per-note performed seconds and cents, beats,
  bars and quantize shifts, and a `revision` (`handoff_revision` counts
  earlier handoffs for the same reference sha256 and range under `--output`).
- **`write_midi`** writes every note unless `--midi-min-confidence` or
  `--midi-skip-out-of-range` is given, and returns the excluded notes for the
  report (`midi_selection` checks them before the output folder is made).
- Every event row has an `id`, both sides' `*_s`, `*_end_s`, `*_pitch`,
  `*_confidence` and `*_note` index, and `reasons`.
- **`write_excerpts`** (with `--excerpts`) writes `excerpts/event-NNN-*.wav`
  for the flagged events that `selected_flags` picks for the report, using
  `excerpt_windows` (previous to next matched pair, ±0.25 s) and the
  `level_match` gain.
- **`listening_copies`** writes `reference-clip.wav` and
  `render-level-matched.wav` (32-bit float). The gain comes from pyloudnorm LUFS,
  falling back to the RMS gain for clips under 0.4 s or near silence.
  **`write_midi`** (with `--midi`) writes `reference-notes.mid` via pretty_midi,
  with times relative to the range start and pitches rounded to semitones.
- **`main`** creates a new `outputs/comparison-*/` folder per run (`mkdtemp`)
  containing `comparison.md` (top `--limit` rows by largest difference, then
  the flagged events in musical order and the detector check),
  `comparison.json` (every event plus the detected notes) and the optional
  audio and MIDI files above. It prints the `.md`
  path. On invalid input it exits with status 2 and prints
  `Comparison failed: …`. `compare.py check` writes
  `outputs/detector-check-*/detector-check.{md,json}` and fails with
  `Detector check failed: …`. `compare.py render` writes
  `outputs/render-*/render.json` with the WAVs and events CSVs and fails with
  `Render failed: …`.

### Scoreflow

`scoreflow/` is a separate package (`python -m scoreflow COMMAND`) that turns a
recording into performance events and then a readable score. It may import
`compare.py`; `compare.py` never imports it. Commands and limits are in
`scoreflow/README.md`, the plan and its release rules in `plans/milestones.md`.

- `transcribe` → `runs/<name>/pass-001/performance.json` (never overwritten).
  Model imports stay inside the engine loaders. `rubato.py` runs an AGPL model
  as a subprocess from its own environment: never import, copy or bundle it.
- `score` → `rhythm.infer_grid` (with `beats.follow` for changing tempo) →
  `hands.split_hands` → `notation.quantize` → `export.write_score`.
  Positions are integer ticks, 24 per quarter. Triplets are the only positions
  not divisible by 3, and `export` relies on that.
- `stems.check_stems` must pass before any stem is transcribed.
- `studio.py` asks a running Unsloth Studio to separate a recording
  (`--separation studio --studio-model ID`). Use only its HTTP API: Studio is AGPL,
  so never copy its code. The API key travels only in `UNSLOTH_API_KEY`, never in
  argv, job lists, logs or replies. `tests/scoreflow/fake_studio.py` stands in for it.
- `web` serves a local page (`scoreflow/web/`, standard library only, plan in
  `plans/web-ui.md`). It runs the CLI as subprocesses and never imports models.
  Every request needs the token cookie, and `Server.artifact` is the only way to
  serve a user file. `POST` also needs the `X-SF-Token` header. The page adds text
  as text nodes, never as HTML. `commands.py` turns forms into argv, `jobs.py`
  runs and cancels them, `interview.py` maps answers to options, and `static/`
  holds plain ES modules. When you add a CLI option, add it to `commands.py` and
  its form. State is in `work/web/`. User guide: `docs/web-ui.md`.
- `evaluate` and `benchmark` score performances, `compare-scores` written scores.
- Tests in `tests/scoreflow/` run offline with stand-ins for models, MuseScore
  and Rubato. Never add a test that needs weights, a GPU or the network.

## Conventions and constraints

- **Input audio and Dorico projects are read-only.** Never write to the user's
  audio files or `.dorico` projects. Every output is a new file. Tests assert inputs are byte-for-byte unchanged.
- Recordings, Dorico projects, caches, reports, transcription runs and samples
  are git-ignored (`*.wav`, `*.ogg`, `*.flac`, `*.dorico`, `/runs/`, `/work/`,
  `/outputs/`, `/samples/`, `/site/`). Do not commit them. Tests generate their
  audio at run time with `tests/sample_audio.py`.
- When reviewing results, read `comparison.md` first. Open `comparison.json`
  only when the detail is needed, because it is much larger.
- The numeric thresholds above are also documented in `docs/how-it-works.md`,
  `docs/report.md`, `docs/troubleshooting.md`, `docs/testing.md`, `docs/usage.md`
and `docs/validation.md`. Update
  those pages when you change a threshold.
- `tests/sample_audio.py` defines `REFERENCE_NOTES`, `RENDER_NOTES` and
  `RENDER_OFFSET_S`, which the end-to-end tests use as expected values. Timing
  assertions allow about ±10 ms because of the 10 ms hop.
- CI: `.github/workflows/tests.yml` runs pytest on Windows and Ubuntu with
  Python 3.12 and 3.14. `.github/workflows/docs.yml` builds the docs on every
  PR and deploys to GitHub Pages (https://andyw98.github.io/music-ai/) on
  pushes to `main`.
- The Sarabande case study in [the report guide](docs/report.md) describes the
  real-audio check and its remaining limitations.

## Audio transcription runs (Dorico)

The workflow: source audio → `reference.wav` → HTDemucs stems → tempo/meter/key
→ per-part MusicXML → `compare.py render` → `compare.py check` (ceiling) →
`compare.py` stem vs part (accuracy) → edit the MusicXML and loop → import into
Dorico → export → final comparison. Dorico is the last step, not the loop.
Compare each part with **its own stem**, never with the mix. Full procedure:
`.agents/skills/dorico-audio-transcription/references/headless-loop.md`.


When asked to transcribe a recording into a new Dorico project, follow the
`dorico-audio-transcription` skill (`.agents/skills/`). **Every transcription
gets its own folder, `runs/<name>/`** — one folder per recording, named for it
(`runs/lumiere-run1/`, `runs/pokemon-run1/`). Put everything that run produces
there: `reference.wav`, `stems/`, `notes.json`, `draft.musicxml`, `render/`,
`run.json`, `report.md`/`report.html`. Never mix two recordings in one folder,
and never touch existing audio, `.dorico` projects, or unrelated repo files.
`/runs/` is git-ignored, so nothing in a run folder is committed. Debugging and execution notes from a real run
(Windows 11, Dorico Pro 6.2.50) are in that skill; the essentials:

- **Long-term memory is the user's Obsidian `Memory` vault** (Obsidian MCP
  tools: `vault_list`, `vault_read`, `vault_append`, `vault_patch`). Read the
  recording's note and `Transcription bugs and fixes.md` at the start of a run;
  append dated results after verified work and verified bugs to the bug log.
  See `.agents/skills/dorico-audio-transcription/references/obsidian.md`.

- **Use the Dorico Maestro MCP server** (not `dorico-mcp-server`, which fails
  against Dorico 6.2). Remote Control must be on in Dorico Preferences → Remote
  (port 4560) and a project must be open. Don't probe the port from the agent
  sandbox — its loopback is isolated; trust `connect_to_dorico()`.
- Install Maestro from the GitHub tarball with `uv pip install --python
  <venv>\Scripts\python.exe https://github.com/romanstark/dorico-maestro/archive/refs/heads/main.tar.gz`.
  Its launcher `.exe` embeds the venv path: create the venv on the real `C:\`
  path (a mapped/sandbox drive such as `Z:` gives `uv trampoline failed to
  canonicalize script path` in Studio). Never hand-patch that exe.
- Copy `session_token.json` to the real `%APPDATA%\dorico-maestro\` if the
  sandbox redirected `APPDATA`. After a fix, refresh the connector in Studio or
  send one more message so the tools load.
- `write_score`/`import_musicxml` need a real `parts` array; a placeholder key
  gives `parts: at least one part is required`. For a full draft, write
  MusicXML to disk (grand staff: treble staff 1, bass staff 2, `<backup>`
  between voices) and call `import_musicxml(path)`. It creates a new flow and
  raises **Flow Import Options** — confirm with computer use (click OK), then
  double-click the new flow tile.
- Record `Version N` in File → Project Info → Project → Other information
  (`Ctrl+I`), Apply, Close, then save and confirm with `read_project_info`.
- Write analysis as short scripts under `runs/<name>/` and run them via the
  terminal; a single huge `python` call can hang. Save intermediate JSON/text.
- **Mixed recordings: separate stems first.** The tracker follows one pitch at
  a time, so on a voice + instruments mix it flips octaves between the vocal
  line and the bass. Unsloth Studio ships HTDemucs as the chat MCP tool
  `generate_audio(workflow="separate")` → `vocals`, `drums`, `bass`, `other`.
  **One command drives the whole loop:** `.agents/skills/dorico-audio-transcription/
  scripts/transcribe.py <run>`. It downloads and converts (`--url`), registers
  the Studio input and prints the `input_id` (`--separate`), fetches and
  verifies the stems (`--fetch-stems`), then runs the analysis, Basic Pitch, a
  MusicXML draft, `compare.py render` and the comparison, and writes
  `report.md`/`report.html` (`--report md|html|both`). Stages are recorded in
  `<run>/run.json`; `--skip` and `--force` control them, `--include`/`--exclude`
  select report sections. It needs sandbox level **low** (or full access) for
  read/write of `C:\Users\<user>\.unsloth\studio\audio`; at high only the MCP
  tools work. Details: `.agents/skills/dorico-audio-transcription/references/
  separation.md` and `headless-loop.md`.
- Tempo: spectral-flux autocorrelation peaks at the eighth-note pulse (e.g.
  0.3628 s → quarter 0.7256 s → 82.7 BPM); chroma self-similarity peaking at
  8 quarters supports 4/4. Don't clamp dB spectra with `max(0, dB)` — it
  zeroes the score. Watch the 2:1 ambiguity: check whether the detected pulse
  is the quarter or the eighth (accent autocorrelation at lag 1 vs lag 2) and
  whether chord changes fall on bar lines before fixing a tempo; a 16th grid
  can be too coarse at a slow tempo (measure the fraction of onsets within
  50 ms before choosing the grid).
