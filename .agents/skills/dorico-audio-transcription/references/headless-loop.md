# The headless loop: tune the score before Dorico

Dorico is slow and its exports are GUI-only. The tuning loop therefore runs on a
pure-Python render of the MusicXML, and Dorico is only the final check.

**One command runs the whole loop.** `scripts/transcribe.py` in this skill:

```powershell
.\venv\Scripts\python.exe .agents/skills/dorico-audio-transcription/scripts/transcribe.py runs/<name> --report both
```

**Every transcription gets its own run folder, `runs/<name>/`** — one folder
per recording, named for it (`runs/lumiere-run1/`, `runs/pokemon-run1/`).
Everything the run produces goes there and nowhere else:

```
runs/<name>/
  reference.wav        the recording, mono 44.1 kHz
  stems/               vocals.wav drums.wav bass.wav other.wav (HTDemucs)
  notes.json           Basic Pitch note candidates per stem
  draft.musicxml       the MusicXML draft
  render/              per-part WAV + events CSV from compare.py render
  run.json             stage state, so a re-run skips what is done
  report.md / .html    the report to read
```

Never put two recordings in one folder. `/runs/` is git-ignored, so nothing in
a run folder is committed; keep the findings in Obsidian memory instead.

It runs every stage whose inputs exist, skips stages already recorded in
`<run>/run.json`, and writes `report.md` and `report.html` in the run folder.
`--report md` (default) or `--report html` picks one format; `--no-report` skips
both. The report is the thing to read — you do not need to open `run.json`.

```
source -> reference.wav -> HTDemucs stems -> tempo/meter/key -> per-part MusicXML
   -> compare.py render -> ceiling -> stem accuracy -> edit the MusicXML, repeat
   -> import into Dorico -> export -> final comparison
```

## The stages and their flags

| Stage | Flag | What it does |
|---|---|---|
| source | `--url URL` or `--audio FILE` | yt-dlp (format 251) + ffmpeg to mono 44.1 kHz `reference.wav` |
| register | `--separate` | writes the Studio input sidecar and prints the `input_id` |
| stems | `--fetch-stems` | copies the newest HTDemucs separation to `stems/` and verifies corr ≈ 0.999 |
| analysis | (default) | tempo candidates, beat phase, alternation, meter, key |
| notes | (default) | Basic Pitch note candidates on the stems -> `notes.json` |
| draft | (default) | one MusicXML part per stem (vocals -> Soprano, bass -> Violoncello) |
| render | (default) | `compare.py render` -> per-part WAV + events CSV (no Dorico) |
| compare | (default) | the detector ceiling, then each part against its own stem |

Draft controls: `--bpm`, `--phase`, `--meter` (default `4/4`), `--key`,
`--grid` (beats per slot, default `0.125`), `--part-stem` (draft from one stem
only), `--draft-name`, `--stem-map Soprano=vocals,Violoncello=bass`.

Loop controls: `--skip source,stems,analysis,notes,draft,render,compare`
(comma list), `--force` (redo stages already in `run.json`).

Report controls: `--report md|html|both`, `--include` / `--exclude` (comma list
of sections: `source,stems,analysis,notes,draft,render,compare,next`).

## A full run

```powershell
$t = ".agents/skills/dorico-audio-transcription/scripts/transcribe.py"
$py = ".\venv\Scripts\python.exe"

# 1. audio -> reference.wav
& $py $t runs/<name> --url https://www.youtube.com/watch?v=XXXX
# 2. register for Unsloth Studio, then call generate_audio(workflow="separate",
#    source={"input_id": "<id>"}) from the chat MCP tools
& $py $t runs/<name> --separate
& $py $t runs/<name> --fetch-stems
# 3. the whole loop: analysis, Basic Pitch, draft, render, compare, report
& $py $t runs/<name> --report both
```

Then read `runs/<name>/report.html` (or `.md`). Edit the MusicXML generator
(`stage_draft` / `build_musicxml` in `transcribe.py`) and re-run with
`--skip notes` so Basic Pitch is not re-run:

```powershell
& $py $t runs/<name> --skip notes --force --report both
```

## What the report tells you

- **Tempo, meter, key** — autocorrelation peaks, the pulse, near-tie rivals, the
  alternation verdict, accent profiles, chroma similarity and the key. Tempo is
  a lead, not a verdict: a 2:1 error is the normal failure, and when the report
  says a rival is within 5 % the draft's onsets must settle it.
- **Detector ceiling** — what `compare.py check` recovers from a clean render of
  the written notes. **About 1.0 means a lower score against a stem is the
  transcription's fault.** A low ceiling is the renderer or the draft, not the
  transcription.
- **Accuracy against stems** — each rendered part against the stem it was
  drafted from. Compare a part with **its own stem**, never with the mix.
  The report warns when a part sits below the tracker's 120 Hz floor: its F1 is
  then not a transcription measure.

## Gotchas that cost a pass

- **Basic Pitch is polyphonic.** On the vocal stem it returns overlapping notes
  (234 overlapping pairs on Pokémon). A monophonic voice cannot hold them, so
  `quantise` shortens the *earlier* note's end at the later note's start — it
  never drops a note and never moves a start. Without that the ceiling was 0.46;
  with it, 0.91.
- **Draft one part per stem.** Splitting one stem by register and then
  comparing those halves with the *other* stem measures nothing (it read
  Violoncello 0.03 against the bass stem). Vocals -> Soprano, bass ->
  Violoncello, each compared with its own stem.
- **Measure the mix for tempo, not a stem.** The drums carry the beat: the
  vocals stem alone gave 96.7 BPM on Pokémon where the mix gives 145.
- **Fix any `warning: bar N sums to …` before reading a report.** A measure whose
  voices do not sum to the bar length shifts every later note, so the whole
  comparison is meaningless until it is fixed. It is also in `render.json`
  under `measure_problems`. On the Lumière draft 2 (`draft2_full`) 60 bars
  failed this way; `draft3_full` passed.
- **Repeated pitches in a render** get a level dip at the boundary instead of a
  gap (60 ms fall, 20 ms rise, to 20 % gain): a gap long enough to read as
  silence would leave a short note (a 32nd at 80 BPM is 93 ms) with too little
  sound. Too deep a dip drops the frame below confidence 0.70 and the reattack
  rule cannot fire — that is why the gain is 0.20, not 0.03.
- **The render measures score content, not instrument sound.** Peaks are
  normalised to 0.5, so level deltas against a stem are meaningless. Pitch and
  timing are not.

## When the loop is done

Import the MusicXML into the workflow-created Dorico project, verify clefs,
range, routing and the first bar on screen, then export the WAV and run the
comparison once more against the original recording. That last pass is the
only one that uses the real sound.

```powershell
& $py compare.py runs/<name>/reference.wav <dorico-export>.wav --event-map <dorico-midi>.mid
```
