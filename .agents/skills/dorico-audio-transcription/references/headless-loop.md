# The headless loop: tune the score before Dorico

Dorico is slow and its exports are GUI-only. The tuning loop therefore runs on a
pure-Python render of the MusicXML, and Dorico is only the final check.

```
yt-dlp -> ffmpeg -> reference.wav
   -> HTDemucs (Unsloth Studio) -> stems/{vocals,bass,other,drums}.wav
   -> tempo / meter / key / beat phase -> grid + bar-1 downbeat
   -> Basic Pitch on the stems -> candidate notes
   -> build MusicXML per part  (bar-sum validator)
   -> compare.py render SCORE.musicxml -> part WAV + events CSV
   -> compare.py check part.wav part-events.csv      (detector ceiling)
   -> compare.py stem.wav part.wav                   (score accuracy)
   -> edit the MusicXML generator, repeat
   -> import MusicXML into Dorico, verify, export, compare one last time
```

## 1. Compare each part with its own stem

The tracker follows one pitch at a time, so `vocals.wav` against the rendered
vocal part, and `bass.wav` against the rendered bass part, are the two
comparisons that mean anything. The mix comparison is a sanity check at most.
Never compare a rendered part with the mix.

## 2. Render the score

```powershell
.\.venv\Scripts\python.exe compare.py render runs/<name>/draft.musicxml --output runs/<name>/render
```

Prints a new `render-XXXX` folder containing:

| File | Contents |
|---|---|
| `draft-mix.wav` | All parts mixed |
| `draft-<part>.wav` | One WAV per part, the file to compare with that stem |
| `draft-<part>-events.csv` | The written notes, for `compare.py check` and `--event-map` |
| `render.json` | Tempo map, end time, gap, file names, note counts |

It takes about 3 s for a 4-minute score. `--gap SECONDS` sets the silence left
at the end of each note (default 0.03) and `--end SECONDS` overrides the
length (default: last note end + 0.5 s).

**Fix any `warning: bar N sums to …` before reading a report.** A measure whose
voices do not sum to the bar length shifts every later note, so the whole
comparison is meaningless until it is fixed. The warning is also in
`render.json` under `measure_problems`. On the Lumière draft 2 (`draft2_full`)
60 bars failed this way; `draft3_full` passed.

## 3. Gate the loop on the detector ceiling

```powershell
.\.venv\Scripts\python.exe compare.py check runs/<name>/render/render-XXXX/draft-soprano.wav runs/<name>/render/render-XXXX/draft-soprano-events.csv
```

`check` scores the detector on the render against the notes it was rendered
from. That is the **ceiling**: if the renderer recovers the written notes, a
low score against the stem is the transcription's fault, not the detector's.
If the ceiling is low, fix the renderer's articulation (`--gap`), not the
score. Only once the ceiling is high does the next step mean anything.

## 4. Measure the transcription

```powershell
.\.venv\Scripts\python.exe compare.py runs/<name>/stems/vocals.wav runs/<name>/render/render-XXXX/draft-soprano.wav --event-map runs/<name>/render/render-XXXX/draft-soprano-events.csv
```

Read `comparison.md` first. The `pitch`, `onset`, `duration` and `level`
columns name the bars that are wrong, which map straight back to the
MusicXML generator. Edit the generator, re-render, re-check, repeat.

## What the renderer does and does not tell you

`compare.py render` uses additive synthesis: a steady harmonic tone per note
with a short attack and release. It measures the **score's content** — pitch,
onset and duration — against clean tones, so the detector hears each note
exactly once. It says nothing about how a Dorico instrument sounds.

- A repeated pitch keeps its full length and gets a level dip at the boundary
  instead of a gap, because a gap long enough to read as silence would leave a
  short note (a 32nd at 80 BPM is 93 ms) with too little sound to detect.
- The peak of each part is normalised to 0.5, so level differences between
  the render and the stem are meaningless. Pitch and timing are not.
- Notes shorter than about 60 ms, or chords inside one part, are where the
  detector itself is weakest — check the ceiling before blaming the score.

## When the loop is done

Import the MusicXML into the workflow-created Dorico project, verify clefs,
range, routing and the first bar on screen, then export the WAV and run the
comparison once more against the original recording. That last pass is the
only one that uses the real sound.
