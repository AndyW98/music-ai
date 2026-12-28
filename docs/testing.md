# Testing

The tests in `tests/` use **synthetic sample audio**: harmonic tones generated
by `tests/sample_audio.py`, with known pitch, timing and level changes. No
recordings are stored in the repository.

## Run the tests

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest
```

The **Tests** GitHub workflow runs the same suite on every pull request, on
Windows and Linux, with Python 3.12 and 3.14.

## What is covered

| Area | Checks |
|---|---|
| `read_audio` | 8-bit, 16-bit, 32-bit integer and float WAV scaling; FLAC and OGG input; stereo shape; empty, NaN, infinite and unreadable audio rejected |
| `track` | Pure tones from 131 Hz to 1760 Hz within 2 cents; a quarter-tone-sharp harmonic tone; frame timing; quiet frames unpitched; silent and too-short ranges rejected |
| `segment` | Splitting on pitch changes and silent gaps; short audible gaps bridged, long or pitch-changing ones not; reattack splits, and no split for low confidence, shallow dips, note edges or vibrato with tremolo; start reasons; short fragments kept as candidates; median and RMS values |
| Boundary regressions | Synthetic audio for a slurred repeated note (split), a breath dropout (bridged) and a short silence (split) |
| Suspect pitches | Octave leaps, octave counterparts, octaves from the written note, instrument range and tracker limits; ordinary leaps not flagged; flags never remove notes |
| MIDI filters | Confidence and range filters with each excluded note reported; no filters by default; command-line report; every filter argument error |
| `analyze` | Sample notes detected; short candidates kept; OGG input; cache hit, renamed-copy hit, range, content and cache-version misses; corrupt cache recovery; input file unchanged; range clamping; stereo; all sample formats; no-notes error |
| `align` | Identical, extra, missing and substituted notes; empty render |
| `compare` | Offset, cents, attack, duration and RMS-adjusted level; unmatched and extra events; no-anchor case; every review-flag rule; mir_eval note match scores |
| `listening_copies` | LUFS match within 0.1 LU; clip covers the selected range; RMS fallback for short clips; float output; inputs unchanged |
| `write_midi` | Note times relative to the range start, rounded pitches, velocity from level, program number |
| Event maps | CSV columns, note names, byte order mark, offset and sorting; every CSV error with its line number; MIDI bars, beats, parts and skipped drums; unreadable MIDI |
| Tracing | Detected pitch, confidence and note index on both sides; review reasons; written but undetected render notes; no mapped written event; render detections with no written note; undetected written events in musical order; far-off pitches ignored |
| Detector check | Perfect match; missed, extra, merged, split and boundary issues; the synthetic validation phrase |
| Excerpts | Context windows from neighbouring pairs; clips, ranges and gain from the command line; inputs unchanged |
| Phrase alignment | Offset voting and ties; a skipped repeat paired by time; gradual drift with one late note (raw and warped attack kept); a long pause of different length; extra and missing notes; an uncertain note left unmatched; the drift bound; sequence as the default |
| Diagnostics | Systematic tuning, pitch, timing, unmatched and drift causes; F1 with tuning and drift removed; adjustments stated; report section; negative times after the offset |
| Notation handoff | Tempo, meter and quantization in the MIDI file; bars, beats and quantization shifts; performed times and cents kept; new revisions per run and per range; every handoff argument error; phrase alignment from the command line |
| `markdown` | Ordering by largest difference; `--limit`; header and missing values |
| MusicXML render | Parts, tempo map and times; a tempo change; `<backup>` voices sharing a measure; chord onsets; tied notes merged; no notes, unreadable XML and score-timewise rejected; synthesis peak, length and repeated-pitch dip; render score seconds and tail; event rows round-trip through the CSV event map reader; the detector recovers every written note of a rendered score |
| Render command line | Per-part WAVs, events CSVs and `render.json`; `check` on the render against its own events scores F1 1.0; `--gap` and `--end`; bad arguments and missing file exit with status 2; `render --help` |
| Transcription loop (`tests/test_transcribe.py`) | Quantise keeps slots strictly increasing and shortens the earlier note's end at an overlap without dropping a note; the MusicXML builder's bars sum to the bar length and ties split notes across bars; the generated MusicXML round-trips through `compare.py`; Markdown and HTML reports have every section, escape text and honour `--include`/`--exclude`; an unmeasurable part (below the tracker's 120 Hz floor) is called out; `--report md|html|both` and `--no-report`; `--help` lists every flag |
| Command line | Full run on the sample pair with expected results and output files; `--event-map`; `compare.py check`; event map errors; `--midi` and `--no-listening-copy`; cache reuse and new folder per run; custom cache, output and limit; every argument and unreadable-file error exits with status 2; `--help` |

## Sample audio

`tests/sample_audio.py` doubles as a demo generator:

```powershell
.\.venv\Scripts\python.exe tests\sample_audio.py samples
```

It writes `samples\reference.wav` and `samples\render.wav`, plus
`samples\validation-render.wav` and `samples\validation-events.csv`, a
synthetic version of the [detector test score](validation.md) with its known
notes:

```powershell
.\.venv\Scripts\python.exe compare.py check samples\validation-render.wav samples\validation-events.csv
``` The `samples/`
folder and all `*.wav` files are git-ignored.

!!! note
    Passing tests show the analysis is correct on clean synthetic tones.
    Real instruments and Dorico sample libraries add vibrato, noise and
    reverb. Use [Validate the detector](validation.md) on a real export.
