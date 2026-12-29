# Local web UI for Scoreflow

A single-user, local browser interface over the existing commands. The CLI stays
the single source of truth: the UI builds the same argv a person would type,
runs it with the repository interpreter, and shows the artifacts it writes.
No model code is duplicated, no behaviour changes, and every existing test
stays green.

## 1. Goal and non-goals

Goal: one command, `python -m scoreflow web`, opens a page from which a user
can go through the whole workflow without touching a terminal: check the
environment, transcribe audio with a chosen engine, inspect the performance,
score and engrave it to PDF, evaluate against labels, and browse past runs and
their artifacts.

Non-goals: multi-user or remote hosting, accounts, editing MusicXML in the
browser, downloading models, replacing the CLI, or re-implementing any
notation logic. There is no `compare.py` tab: the user intends to deprecate
`compare.py` if the Scoreflow path works better, so the UI is built for
Scoreflow only and `compare.py` is not wired in (see section 12).

## 2. Constraints from this repository

- **No new runtime dependency.** `requirements.txt` stays as it is. Use the
  standard library: `http.server.ThreadingHTTPServer`, `subprocess`,
  `secrets`, `json`, `webbrowser`, `mimetypes`. Front end is plain
  HTML/CSS/JS with no build step and no CDN, so it works offline.
- **Windows first**, Python 3.12+, run from the repo `.venv`
  (`.\.venv\Scripts\python.exe -m scoreflow web`), with PowerShell paths
  normalised by `Path`.
- **The CLI is the contract.** Every action is a subprocess of the same
  interpreter running `python -m scoreflow <command> ...` with `cwd` set to
  the repo root. Exit 0 is success, exit 2 is a reported failure. For
  `transcribe`, `score`, `evaluate`, `benchmark` and `compare-scores` the last
  stdout line is the path of the artifact written; `doctor` prints JSON
  instead, which the server parses. stderr text such as
  `Scoreflow failed (...)` is shown to the user unchanged.
- **Existing conventions.** Runs live in ignored `runs/<name>/pass-NNN/`
  (`score-NNN` beside the performance), reports in ignored `outputs/<kind>-*`,
  scratch in ignored `work/`. Inputs are read-only. A run folder is created
  by scoreflow itself with exclusive creation and never reused, so the UI must
  not pre-create it.
- **Offline tests.** `tests/scoreflow/test_web.py` uses a temporary root and
  generated fixtures, with no weights, GPU or network, on Windows and Ubuntu.
- **Docs.** New page `docs/web-ui.md`, nav entry in `zensical.toml`, a short
  section in `scoreflow/README.md` and an `AGENTS.md` architecture bullet.

## 3. Module layout

```
scoreflow/web/__init__.py   serve(host, port, browser, allow_dirs) -> int
scoreflow/web/server.py     Handler: routing, session token, path safety, files
scoreflow/web/jobs.py       JobManager: start, status, log, cancel, queue
scoreflow/web/runs.py       Discovery: runs, passes, scores, outputs, settings
scoreflow/web/static/       index.html, app.css, app.js, views/*.js
scoreflow/__main__.py       adds the `web` subcommand (only change to the CLI)
tests/scoreflow/test_web.py
```

`python -m scoreflow web [--host 127.0.0.1] [--port 8765] [--no-browser]
[--allow-dir PATH]...`. It binds loopback, prints the URL with its token, opens
the default browser, and serves until Ctrl+C. A busy port picks the next free
one and prints what it chose.

## 4. HTTP API (JSON)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/state` | repo root, interpreter, engine availability, saved settings, token check |
| GET | `/api/doctor?device=&models_dir=&probe_pdf=` | runs `doctor` (cached 30 s); shows packages, device, ffmpeg, MuseScore, model hashes, errors |
| GET | `/api/runs` | every `runs/<name>/pass-*` summary, plus its `score-*` folders |
| GET | `/api/runs/<name>/<pass>` | full `performance.json` summary, notes (paged), artifacts |
| GET | `/api/outputs` | recent `outputs/<kind>-*` folders with their report and json |
| GET | `/api/interview` | the instrument/vocal interview catalogue: each choice, whether it is available, and the engine and `score` args it maps to (section 7.3) |
| POST | `/api/transcribe` | validates the form, starts a job: `transcribe <audio> --run <name> --engine ...` |
| POST | `/api/score` | starts a job: `score <performance.json> ...` (optionally `--engrave pdf`) |
| POST | `/api/evaluate` `/api/benchmark` `/api/compare-scores` | starts a job for the matching command |
| POST | `/api/upload` | streams an audio file into `work/uploads/`, returns its path |
| POST | `/api/convert` | `ffmpeg` to WAV in `work/uploads/` when the upload is not libsndfile-readable |
| GET | `/api/jobs` `/api/jobs/<id>` | list, or one job: state, exit code, log tail, discovered artifacts |
| POST | `/api/jobs/<id>/cancel` | kill the process group |
| GET | `/api/file?path=&download=` | serve an artifact from an allowed root, with Range support for audio |
| GET/POST | `/api/settings` | `work/web/settings.json`: models dir, MuseScore path, device, output dir, Rubato worker |

Requests carry the session token in an `X-SF-Token` header (set from the URL
`?token=` on first load into a `SameSite=Strict` cookie). Responses are
`no-store`. Errors are `{"error": "<text>"}` with status 400 for bad input and
409 for a run name that already exists.

## 5. Safety

- **Loopback only by default.** `--host` other than 127.0.0.1 prints a warning
  and refuses unless `--allow-remote` is given; no auth beyond the token.
- **Token.** `secrets.token_urlsafe(24)` per launch, checked on every
  `/api/*` call. A page opened without it gets a 403 and a "restart the server
  and use the printed link" message. This blocks other local pages from
  driving the server (CSRF) and DNS-rebinding is limited by checking the
  `Host` header is `127.0.0.1:<port>` or `localhost:<port>`.
- **Path safety.** Every `path` is resolved and must be inside an allowed
  root: the repo root, `--allow-dir` folders, and the folder a file was
  uploaded to. Anything else is 403. Symlinks are resolved before the check.
- **No shell.** `subprocess.Popen(argv_list, shell=False)` with an explicit
  `cwd`; nothing user-supplied is interpolated into a command string. Run
  names are checked with the same regex the CLI uses
  (`[A-Za-z0-9_-][A-Za-z0-9_.-]*`, no trailing dot) before a job starts.
- **Cancel.** On POSIX the child gets its own process group and is killed with
  `SIGTERM` then `SIGKILL`; on Windows `CTRL_BREAK_EVENT` then `TerminateProcess`.
  A cancelled run leaves a partial folder, which is reported, never deleted.
- **Uploads** go to `work/uploads/<uuid>/<original name>` (name sanitised),
  size-capped (default 2 GB) and streamed to disk, never held in memory.

## 6. Job model

Inference is minutes long (dettato on a 164 s mix took ~4 min on CPU, Rubato
~20 s per excerpt), so every command runs as a background job.

- One job at a time by default, with a FIFO queue and a `max_parallel` setting
  (default 1) because inference saturates the CPU. `score` and `evaluate` are
  short and may run beside a transcription.
- A job records: id, argv, cwd, state (`queued|running|done|failed|cancelled`),
  start/end time, exit code, stdout/stderr lines, and the artifact paths parsed
  from the last stdout line plus a directory scan of the folder it names.
- The page polls `/api/jobs/<id>` every 1 s while a job is running and shows
  elapsed time, the log tail and, on success, buttons for the artifacts
  (listen, view MusicXML, open PDF, download).
- `doctor` is synchronous and cached briefly; it takes a few seconds.
- Server shutdown does not kill a running job's folder; the next start lists
  the orphaned `runs/<name>/` so nothing is hidden.

## 7. Screens

A left sidebar lists the steps in workflow order and highlights where the
current run is; the main pane shows the active step. State for a chosen run is
kept in the URL hash so refresh returns to the same step.

### 7.1 Setup / Doctor

Calls `doctor`. Shows a table of the six required packages (numpy, scipy,
soundfile, pyloudnorm, mir_eval, pretty_midi) and the four optional ones
(torch, basic-pitch, onnxruntime, dettato), the chosen device with any CPU
fallback reason, ffmpeg path, MuseScore path, and the model hashes for
`--models-dir`. A "Probe PDF" button runs `--probe-pdf`. Errors from
`info.errors` are listed in red. This screen tells the user what is missing
before they try to transcribe.

### 7.2 Audio

- Drop a file or pick one; it uploads to `work/uploads/`. If libsndfile cannot
  read it (or it is a video), offer "convert with ffmpeg to 48 kHz stereo WAV"
  and keep the original.
- Optional excerpt: two sliders/number boxes for `--start-s` and `--end-s`
  with a waveform (drawn on a `<canvas>` from a decimated peak envelope
  computed server-side with `soundfile`, or in the browser via
  `AudioContext.decodeAudioData`).
- A short summary: duration, sample rate, channels, format. Warn when the
  rate is below 40 kHz that dettato will skip drums.

### 7.3 Transcribe — the instrument and vocal interview

The first screen after the audio is a short interview modelled on
Songscription's (observed by clicking through songscription.ai on
2026-12-28). It replaces the raw engine form as the default path: the user
answers musical questions, and the answers choose the engine and fill the
`score` options. A "Show CLI options" link on each step shows the exact
`scoreflow` command the answers will build.

Songscription's flow, in its own order, for reference:

1. **Which instrument?** — Solo instrument: Piano, Acoustic guitar, Violin,
   Flute, Tenor sax, Trumpet, Bass guitar, Double bass, Drums, Vocals,
   Accordion arrangement (all but Piano marked Beta). Several parts:
   Piano + vocals, Lead sheet, Chord chart, Multi-Instrument.
2. **What does your recording contain?** (after a solo choice) — Only one
   instrument / Multiple instruments / I'm not sure.
3. **Is <instrument> one of the instruments in this recording?** — Yes / No /
   I'm not sure.
4. **How should we transcribe it?** — Transcription (the notes exactly as
   played) or Arrangement / cover.
5. **Ready to transcribe** — Recording, Instrument, Result (when an
   arrangement), Lyrics (Automatic / Paste your own / Off), and optional
   Key signature (15 major/minor pairs), Time signature (2/4…12/8, 2/2, 3/2,
   common, cut), Tuning (guitar tunings), a rights-confirmation checkbox, then
   Start transcription.

Our interview follows the same questions and wording where the answer maps
onto something Scoreflow can do, and is honest where it cannot:

**Step 1 — Which instrument?** The same two groups, but only the choices
Scoreflow can serve:

- *Solo instrument*: Piano (Rubato engine, recommended for solo piano per
  milestone 5), Vocals, Flute, Violin, Acoustic guitar, Bass guitar,
  Double bass, Trumpet, Tenor sax, Drums. Each sets the expected part and the
  engine: Piano → `rubato` (with a "Use dettato instead" fallback); the
  monophonic solo instruments → `dettato` or `basic-pitch`; Drums → a note
  that Scoreflow transcribes drums only as a dettato track and leaves them out
  of the score (see the limits in `scoreflow/README.md`).
- *Several parts*: Multi-Instrument (dettato, the default for a mix),
  Piano + vocals (dettato with `--layout piano`), Lead sheet and Chord chart
  — the last two have no Scoreflow equivalent (no chord symbols, no lyrics),
  so they are shown disabled with "not available yet".

**Step 2 — What does your recording contain?** Only asked after a solo
choice, as in Songscription: Only one instrument / Multiple instruments /
I'm not sure. "Multiple instruments" switches the engine to dettato and turns
on separation (stems) if a stems folder is available; "Only one instrument"
keeps the solo engine.

**Step 3 — Is <instrument> one of the instruments in this recording?**
Same three answers. "Yes" keeps the chosen instrument as the target part;
"No" suggests Multi-Instrument; "I'm not sure" leaves dettato to label the
parts. This is where Scoreflow's real gap shows: it has no "focus on just
this part" model. The honest behaviour is to run dettato and then show the
part table with the chosen instrument highlighted, plus a note that notes
from other instruments are still transcribed (dettato labels 73 instruments
from `dettato.grouper.instruments`, e.g. `acoustic_guitar`, `voice`,
`piano`, `double_bass`).

**Step 4 — How should we transcribe it?** Transcription or Arrangement /
cover. Scoreflow only does Transcription; Arrangement / cover is shown
disabled with "not available".

**Step 5 — Ready to transcribe** (the review screen): Recording, Instrument,
Result (only when an arrangement was chosen), Lyrics (Automatic / Paste /
Off), and the optional Details:

- **Key signature** — the same 15 major/minor pairs, mapped to the 30 key
  names `rhythm.KEYS` accepts (`C major` … `A minor`, both spellings).
  "Detect automatically" passes no `--key`.
- **Time signature** — only the four `score --meter` accepts: 2/4, 3/4, 4/4,
  6/8. The others Songscription lists (5/4, 3/8, 7/8, 9/8, 12/8, 2/2, 3/2,
  common, cut) are shown disabled with "Scoreflow currently writes 2/4, 3/4,
  4/4 or 6/8". "Detect automatically" passes no `--meter`.
- **Tuning** — guitar tunings are a Songscription feature for tabs; Scoreflow
  has no tabs or tuning model, so this step is omitted.
- **Lyrics** — Scoreflow has no lyric or vocal alignment, so the step is
  omitted (a one-line note says so).
- A rights-confirmation checkbox is not needed locally; the audio never
  leaves the machine, and the UI says so instead.

Then "Transcribe" starts the job. The answers are stored in the run's
`work/web/settings.json` and echoed on the Performance and Score screens.
While the job runs the screen shows the log tail and elapsed time; cancel is
available.

A "Use the engine form instead" link exposes the raw form from the original
draft of this plan: run name, engine (`dettato` default, `basic-pitch`,
`rubato`), device (`auto`/`cpu`/`cuda`, cuda greyed out when doctor says it is
unavailable), separation (`none`/`stems`/`studio` with `--stems-dir`,
`--studio-dir`, `--studio-group`), models dir, start/end. Incompatible
combinations stay disabled and explained (`rubato` requires
`separation none`; `--stems-dir` requires `separation stems`).

On success the screen moves to the Performance view, with the parts dettato
found shown against the instrument the user chose.

#### What the interview cannot do (and the UI must say so)

| Songscription capability | Scoreflow today |
|---|---|
| Focus on one instrument and ignore the rest of the mix | No per-instrument model; dettato labels all parts and transcribes them all |
| Arrangement / cover at a difficulty level | Not implemented |
| Piano + vocals, lead sheet, chord chart | `--layout piano` gives piano staves; no chord symbols or lead-sheet mode |
| Lyrics | None |
| Guitar tabs and tunings | None |
| Time signatures beyond 2/4, 3/4, 4/4, 6/8 | `--meter` accepts only those four |
| Piano fingerings | None |
| Editing the score in the browser | Read-only views of the artifacts |

These limits belong on the interview screen itself, not buried in a README, so
the user is not promised a result the pipeline cannot give. They also make a
useful backlog: per-part filtering is the first one worth building, because
it is what "choose one instrument" means to a user.

### 7.4 Performance (inspect)

Reads `performance.json` and shows:

- summary: engine, device, version, duration, inference seconds, load seconds,
  peak memory, tuning cents, drums count and router confidence, notes
  transcribed/dropped/inserted/grouped;
- a part table (part, notes, pitch range, drum flag, program) with per-part
  visibility toggles;
- a piano-roll canvas: time on x, pitch on y, one colour per track, drums on a
  strip; zoom and scroll; hovering a note shows its id, part, start/end,
  pitch, velocity;
- a note table (paged) with the same fields as `performance.json` notes;
- artifact buttons: listen to `performance.mid`, download `performance.json`.

### 7.5 Score

Form mirroring `score`, each field marked "estimated" unless the user sets it:

- qpm, phase-s, meter (2/4, 3/4, 4/4, 6/8), key, pickup-q, grid
  (auto, 1, 1/2, 1/4, 1/8, 1/3), layout (parts, piano), reduce, title, output;
- engrave: none / pdf, plus a MuseScore path (from settings) when pdf is
  chosen; a timeout field.

Submitting starts a `score` job. On success the screen shows the report as
rendered Markdown (tempo, first beat, meter, key, pickup, grid, the tempo
candidates, counts of merged and excluded notes) and the "Check by ear" list as
callouts. If the rhythm was estimated, it offers to re-run with the user's
`--qpm`/`--phase-s`/`--key` prefilled — the main loop the report recommends.
Artifacts: `score.musicxml` (shown as text with a syntax highlight, and a
"download" button), `score.mid` (playable), `events.csv` (table),
`score.json` (the options and estimates), `score.pdf` (embedded via
`<iframe>`/`<embed>` with a download link).

### 7.6 Evaluate / Benchmark / Compare scores

- Evaluate: pick a prediction (`performance.json`, `.mid`, `.midi`, `.csv`) and
  a truth file, optional `--latency-s` and `--group-by part`. Shows the same
  table as `evaluation.md` (Pooled, Part-aware, per part; precision, recall,
  F1, F1 with ends) and the raw `evaluation.json`.
- Benchmark: pick two performance JSONs and an optional truth; shows
  agreement F1, duplicates, per-engine summaries and accuracy/part-aware
  numbers when truth is given.
- Compare scores: pick one or more MusicXML scores and a truth MusicXML;
  shows the comparison table (attacks, lengths, staff, spelling, bar position,
  edits per 100 notes, the halved/doubled flag).

### 7.7 Runs and outputs browser

- Every `runs/<name>/pass-NNN/` with its engine, date, note count, and nested
  `score-NNN` folders with their tempo/meter/key and whether a PDF exists.
- Every `outputs/<kind>-*/` folder with its report and json.
- Selecting a run jumps into the Performance/Score/Evaluate views for it.
- Nothing is editable or deletable from the UI; folders are the source of
  truth, and a run folder is never reused.

## 8. Front end

- `index.html` loads `app.css` and `app.js` (a tiny hash router: `#/setup`,
  `#/audio`, `#/transcribe`, `#/run/<name>/<pass>/performance|score|evaluate`,
  `#/outputs`). No framework, no bundler, no network.
- `fetch` wrapper adds the token header and turns a JSON error into a visible
  banner. Long operations use the job polling described above.
- Rendering Markdown: a ~40-line renderer for headings, tables, lists and
  paragraphs is enough for the report files, or the server converts to HTML
  with a small helper (no dependency either way).
- Accessibility: labels on every field, keyboard-reachable controls, and the
  canvas piano roll has a text alternative (the note table).
- Responsive down to a laptop screen; the sidebar collapses.

## 9. Tests (offline)

`tests/scoreflow/test_web.py`, using `tmp_path` as the repo root and the
existing generated fixtures and fake engines (as `test_transcribe_cli.py`
does):

- start the server on port 0 in a thread; assert `/api/state` requires the
  token and `/api/runs` lists an empty list;
- path safety: `/api/file` refuses `../`, an absolute path outside the root
  and a symlink out; accepts an artifact inside a run;
- upload: a small WAV arrives byte-identical; a name with `..` is sanitised;
- run-name validation rejects `a/b`, `..`, a trailing dot, and an existing
  run name with 409;
- job lifecycle with a monkeypatched short command: queued → running → done,
  artifacts discovered, cancel kills and reports `cancelled`;
- `score` job on a fixture performance writes a `score-NNN` folder and the
  artifact list contains `score.musicxml`, `score.mid`, `events.csv`,
  `score.json`, `report.md` (PDF only when a fake MuseScore is supplied, as
  `test_engrave.py` does);
- discovery: a planted `runs/x/pass-001/performance.json` and a `score-001`
  appear in `/api/runs` with the right summary;
- interview: every offered key-signature pair maps to a name in `rhythm.KEYS`;
  every offered time signature is one of `score --meter`'s four; unavailable
  choices (Lead sheet, Chord chart, Arrangement, Drums) are returned disabled
  with a reason; choosing Piano selects the `rubato` engine and choosing
  Multi-Instrument selects `dettato`; the argv built from the answers is the
  one the CLI accepts (run it through `main` with a fake engine);
- a smoke test that `main(["web", "--no-browser", "--port", "0", ...])` starts
  and stops cleanly.

Keep CI model-free: no test loads a real engine, calls MuseScore or touches
the network.

## 10. Phases

| Phase | Deliverable | Done when |
|---|---|---|
| 1 | `scoreflow/web/` skeleton, token, path safety, static shell, `/api/state`, `/api/doctor`, `/api/runs`, `/api/file` | tests for safety and discovery pass; page shows doctor and an empty run list |
| 2 | JobManager, `/api/transcribe` + `/api/score` + `/api/evaluate`, upload/convert, log polling | a job started from the page produces a run folder and artifacts; cancel works |
| 3 | Screens: Setup, Audio, the instrument/vocal interview (7.3) + the raw engine form, Performance, Score (with PDF), Evaluate | the whole demo (3-note reference.wav) runs from the browser to a PDF, and the interview's answers build the right `transcribe`/`score` argv |
| 4 | Runs/outputs browser, Benchmark and Compare-scores screens, settings | every CLI command reachable from the UI |
| 5 | Docs page, README section, AGENTS bullet, polish (piano roll zoom, accessibility) | `zensical build --strict` passes, docs describe the UI |
| 6 | (dropped) `compare.py` tab — the user intends to deprecate `compare.py`; see section 12 | — |

## 11. Risks and open questions

- **Long jobs and the browser:** a 20-minute dettato run on a full song means
  the page must survive a refresh. Jobs live in the server, not the page, so a
  refresh re-attaches by id; but a server restart loses a running job's
  process. The orphaned `runs/<name>/` is still listed. Decide whether to
  record jobs to `work/web/jobs.json` so they can be listed after a restart.
- **CPU contention:** inference uses every core; running `score` beside it is
  fine, two transcriptions are not. The queue default of 1 handles this.
- **Windows process cancel:** `CTRL_BREAK_EVENT` needs a new process group;
  verify on the real machine that a cancelled dettato leaves no python child.
- **Model paths:** the models dir is a Windows path in settings; validate it
  with `doctor --models-dir` before offering the engine.
- **PDF in the browser:** MuseScore PDFs are ordinary PDFs; if the user's
  browser has no inline PDF viewer, the download button is the fallback.
- **Scope of "entire workflow":** the UI covers `scoreflow` only (audio →
  MIDI → score → PDF → evaluation). `compare.py` is deliberately not wired in
  because it is a deprecation candidate; section 12 lists what the UI will
  still need from it if it goes.
- **The interview promises more than the pipeline can do.** Songscription's
  "choose one instrument" extracts only that part; Scoreflow has no
  per-instrument model. The UI must show the limit on the screen (7.3, the
  table at the end). Per-part filtering of a dettato run (keep notes whose
  `part` matches the chosen instrument before `score`) is the cheapest first
  step and is a candidate for phase 3 if the gap matters more than the raw
  form.
- **Interview state is per run, not per session.** The answers choose the
  engine and the `score` options, so they are saved with the run
  (`work/web/settings.json` keyed by run name) and re-shown on the
  Performance/Score screens; changing an answer after transcription starts
  only changes the `score` step, not the engine that already ran.

## 12. Deprecating `compare.py` later

The UI has no `compare.py` tab, so nothing here blocks its removal. But
`scoreflow` still imports five symbols from `compare.py`, and a deprecation
must move them first or the package breaks:

| Symbol | Used by | What it is |
|---|---|---|
| `compare.new_folder` | `evaluate.py`, `benchmark.py`, `scorediff.py`, `doctor.py` | `mkdtemp` under `outputs/` |
| `compare.Note` | `evaluate.py` | 5-field dataclass passed to `note_scores` |
| `compare.note_scores` | `evaluate.py` | the `mir_eval` onset/pitch and onset/pitch/offset metrics |
| `compare.midi_events` | `evaluate.py` | MIDI → event dicts (drum tracks excluded) |
| `compare.csv_events` | `evaluate.py` | CSV `time_s`/`pitch` → event dicts |

Those five are about 110 lines, plus the helpers they call — `parse_pitch`,
`optional`, `bar_beat` and the three tolerance constants (`ONSET_TOLERANCE_S`
= .05, `PITCH_TOLERANCE_CENTS` = 50, `OFFSET_RATIO` = .2) — about 140 lines
in all. They depend only on numpy, pretty_midi, mir_eval and the standard
library. Before `compare.py` is deleted, copy them into `scoreflow` (for
example `scoreflow/events.py` for the two readers and `scoreflow/metrics.py`
for `note_scores` + `Note`, with `new_folder` beside them) and change the
five imports; `scoreflow` then has no import of `compare`.

Also outside `scoreflow`, and therefore out of scope for the UI but part of the
same decision:

- `.agents/skills/dorico-audio-transcription/scripts/transcribe.py` uses
  `compare` heavily (`analyze`, `compare`, `check_detector`, `match_written`,
  `read_event_map`, `render_score`, `synthesize`, `render_events`, `Note`,
  `RENDER_GAP_S`, `RENDER_RATE`, `TRACKER_LOW`). The skill's headless loop
  (`render` → `check` → `compare` stem vs part) is the `compare.py` workflow;
  the skill would need a Scoreflow equivalent or would go with it.
- `tests/test_compare.py` (1,484 lines, 23 classes) tests `compare.py` and
  goes with it. Three scoreflow tests also call into it and would need the
  same five symbols moved: `tests/scoreflow/test_baseline.py`
  (`compare.check_main`), `tests/scoreflow/test_score.py`
  (`compare.musicxml_parts` — a sixth symbol, only used by tests, to move or
  replace), `tests/test_transcribe.py` (`compare.musicxml_parts`,
  `compare.render_score`).
- The docs (`docs/*.md`), `AGENTS.md` and `README.md` describe `compare.py`
  as the main tool; they would need a Scoreflow rewrite, and
  `docs/web-ui.md` would become the primary usage page.
- `scoreflow/scorediff.py:read_score` already parses MusicXML itself, so the
  score-comparison path needs nothing from `compare.py` beyond `new_folder`.

The clean order is: move the five (plus `musicxml_parts` if tests keep it),
drop the `compare` imports, then delete `compare.py` and its tests. The UI is
unaffected either way because it only ever calls `python -m scoreflow`.
