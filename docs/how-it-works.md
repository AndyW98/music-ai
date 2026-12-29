# How it works

`compare.py` runs the same analysis on both files and then compares the two
note lists.

```mermaid
flowchart LR
  A[Audio file] --> B[read_audio]
  B --> C[track: pitch every 10 ms]
  C --> D[segment: frames into notes]
  D --> E[(cache)]
  E --> F[align reference and render notes]
  F --> G[compare: cents, ms, dB]
  G --> H[comparison.json and comparison.md]
  G --> I[listening copies, excerpts and MIDI]
  M[(optional event map)] --> J[trace to written events]
  F --> J
  J --> G
```

## 1. Reading audio

Files are read with [soundfile](https://github.com/bastibe/python-soundfile)
(libsndfile), so WAV in any PCM or float format, FLAC and OGG Vorbis all work.
Samples are scaled to about −1 to 1. Stereo is mixed to mono for pitch tracking. Peak and RMS are
measured on all channels within the selected range.

## 2. Pitch tracking

The tracker uses the **YIN** method. Every **10 ms** it examines a
**40 ms** window and looks for the repeating period of the waveform between
about **120 Hz and 2400 Hz**. Then:

- Frames quieter than 0.8% of the clip's peak are treated as silence.
- Frames with confidence below 0.70 are treated as unpitched.
- The period is refined between samples, so the estimate is finer than one sample.

## 3. Segmenting into notes

Consecutive pitched frames form a note. A note ends when a frame is unpitched,
or when the pitch moves more than **65 cents** away from the median of the
previous five frames. Pitch stability and attack evidence are then weighed
together:

- **Voicing gaps are bridged.** Up to **three** unpitched frames (30 ms) are
  joined into the surrounding note when they are audible but not periodic,
  such as a breath or a tracker dropout, and the pitch on both sides agrees
  within 65 cents. Silent frames, below the level gate, always end a note.
- **Reattacks split a note.** A stable note is split where its level dips at
  least **6 dB** below the loudest frame of the previous 100 ms and rises at
  least 6 dB within the next 50 ms, while the tone stays clearly pitched
  (confidence **0.85** or more). This catches a slurred repeated note. Breath
  and noise lower the confidence, and vibrato or a slow swell does not dip
  that far, so they do not split a note.

Notes shorter than **55 ms** are not used, but they are kept in the JSON as
`candidates` with the reason. Each note records why it starts
(`start_reason`) and any bridged `gaps`. Each note's pitch is the median of
its pitched frames, so vibrato averages out.

## 4. Caching

The analysis (frames and notes) is stored as JSON in the cache folder. The
file is named by a SHA-256 hash of the analysis version, the requested time
range and the audio file's bytes. See [Caching](usage.md#caching).

## 5. Matching notes

The two note lists are aligned with dynamic programming, much like an edit
distance:

- Pairing two notes is free if their pitches are within 35 cents. The cost
  then rises by 1 per 100 cents, up to 1.75. A difference in duration adds up
  to 0.35.
- A pair more than 300 cents apart is excluded. Leaving a note unmatched on either side costs 1.

The report describes detected events. A missed detection, an ornament, or a written
note error can all produce an unmatched event. Audio is never stretched.

### Phrase alignment

With `--align phrase`, pairing also follows **where** notes are played, so
local tempo changes and repeats are handled:

1. Every same-pitch note pair votes for its start difference, in 0.25 s bins.
   The bin with the most votes gives the overall offset, and a tie goes to the
   smallest offset. A repeated phrase that the render plays only once is then
   paired with the copy at the right time.
2. Notes are aligned as above, but only pairs within `--max-drift` (default
   **1 s**) of that offset are allowed.
3. A **local time map** is fitted through the pairs within 60 cents. Pairs
   whose offset differs by more than 0.25 s from the other pairs within 2 s
   are left out of the map. At each pair, the map is a robust
   [Theil–Sen line](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.theilslopes.html)
   through the *other* pairs within **2 s**, read off at that note. With fewer
   than three other pairs, it is their median offset, this note included.
   The map follows gradual drift, and each note keeps its own timing error.
4. Notes are aligned once more (twice in all), allowing only pairs within
   **0.25 s** of the map, and drift at most `--max-drift` from the overall
   offset. A note that does not fit, such as an uncertain passage, is left
   unmatched on both sides.

Raw timestamps are never changed. `onset_ms` is still measured after the
constant offset only. Phrase alignment adds `warped_onset_ms` (after the local
map) and `local_offset_s` to each matched pair.

## 6. Measuring

- **Offset:** the start difference of the first matched pair whose pitches
  are within 60 cents. It is subtracted from every attack difference. When at
  least half the pitch-matched pairs cluster within 0.25 s of their median
  offset, that median is used instead, so one mispaired or mistimed opening
  note cannot shift every later row. Phrase alignment keeps the first pair:
  the spread there is drift, which the local time map absorbs.
- **Pitch:** `(render − reference) × 100` cents.
- **Duration:** the difference in note length, in ms.
- **Level:** `20·log10(render note RMS / reference note RMS)` plus the gain
  that matches the two clips' overall RMS.
- **Note match score:** [mir_eval](https://github.com/mir-evaluation/mir_eval)'s
  `transcription.precision_recall_f1_overlap`, with onsets within 50 ms and
  pitch within 50 cents after removing the offset. It is calculated a second
  time with note ends required within 20%.

### Explaining the score

The strict F1 stays the baseline. The report then separates its causes:

- **Systematic tuning** is the median pitch difference of the matched pairs,
  for example from a different A4 or a temperament.
- Each reference note is counted as `unmatched`, `pitch` (more than 50 cents
  off even after removing the tuning), `tuning` (off only because of it),
  `timing` (attack more than 50 ms off), `drift` (more than 50 ms off only
  before the local time map), or `within tolerance`.
- The F1 is calculated again with the tuning removed, and, with phrase
  alignment, with the local drift removed and with both removed. These are
  diagnostics only. No measurement in the report is corrected.
- Pitch, attack, duration and level are summarised separately (median,
  median size and largest).

## 7. Listening copies and MIDI

- [pyloudnorm](https://github.com/csteinmetz1/pyloudnorm) measures each clip's
  integrated loudness (ITU-R BS.1770). The render copy gets the gain that makes
  the two equal. Clips too short to measure (under 0.4 s) use the RMS gain instead.
- With `--excerpts`, each flagged event in the report gets a reference clip
  and a render clip. Both run from the start of the previous matched pair to
  the end of the next one, plus 0.25 s, so they cover the same notes. The
  render clip gets the listening copy's gain.
- With `--midi`, [pretty_midi](https://github.com/craffel/pretty-midi) writes
  the reference's detected notes to a MIDI file. MIDI velocity is 100 for the
  loudest note, minus 2 per dB quieter, with a minimum of 20. Every
  detected note is written unless you ask for a filter
  (`--midi-min-confidence`, `--midi-skip-out-of-range`). The report counts
  the notes left out and the JSON lists each one with its reason. Candidates
  shorter than 55 ms are never written.
- `notation-handoff.json` records the choices behind the MIDI file: tempo,
  meter and quantization grid (all off unless given), each written note's
  performed start and end in seconds and its cents next to the written
  pitch, beat and bar, and how far quantization moved it. Each handoff is
  numbered: the revision counts the earlier handoffs in the output folder
  from the same reference audio and range.

## 8. Suspect pitches

Detected notes are checked for likely octave errors and out-of-range pitches.
Each finding is a **review flag** with its reason and the pitch evidence. No
note is ever removed or changed.

| Flag | When |
|---|---|
| `octave_leap` | A note is an octave (or two), within 50 cents, from both of its neighbours on the same side, in the same direction. |
| `octave_counterpart` | An unmatched reference event and an extra render event are next to each other, within 100 ms of the same place and an octave apart. Alignment never pairs notes more than 300 cents apart, so an octave error shows up this way. |
| `octave_written` | With an event map: a note has no written event at its pitch, but there is one an octave away within 100 ms. |
| `instrument_range` | With `--instrument-range`: a note is more than 50 cents outside the range. |
| `tracker_limit` | A note is within a semitone of the tracker's 120 Hz or 2400 Hz limit, where octave errors are more likely. |

## 9. Tracing events to the score

With `--event-map`, each detected render note is paired with a written note
using mir_eval's `transcription.match_notes`: attacks within **100 ms** and
pitch within **50 cents**, with note ends ignored. Each pairing is one-to-one.

- A row with a render detection takes that detection's written note, if any.
  A matched pair whose render note has no written note is flagged for review.
- A reference note with no render detection looks for an unused written note
  at the same pitch (within 50 cents) between the neighbouring render
  detections. If there is one, the note is written but was not detected in the
  render. Otherwise there is no mapped written event for it.
- Written notes still unused become `undetected written event` rows.

The same pairing drives the [detector check](report.md#detector-check). A
matched detection counts as a boundary error when its attack is more than
**30 ms** or its end more than **100 ms** from the written note.

## 10. Rendering a MusicXML score

`compare.py render` turns a score into audio without Dorico, so a transcription
can be tuned before the final export. It is a separate path from the pipeline
above and shares only the reader, tracker, segmenter and detector check.

- The score is read with Python's `xml.etree.ElementTree`. `divisions` sets
the units, `<backup>` and `<forward>` move the cursor, `<chord>` notes share
the previous onset, and tied notes are merged into one. `<sound tempo>` gives
the tempo map, whether it sits inside a `<direction>` or directly under
`<measure>` (Dorico's export writes it there); bar and beat come from the
measure number and the time signature. Only `score-partwise` is read.
- Each note is a steady additive tone (five harmonics) with an 8 ms attack and
a 12 ms release. Every note is played `gap` seconds short (default **30 ms**,
minimum **60 ms** of sound) so the tracker hears a fresh attack.
- A repeated pitch keeps its full length and gets a **level dip** at the
boundary instead (60 ms fall, 20 ms rise, down to 20 % gain). A gap long enough
to read as silence would leave a short note — a 32nd at 80 BPM is 93 ms — with
too little sound to detect. The dip is what the tracker's `reattacks` rule
detects. A deeper dip drops the frame below the 0.70 confidence floor, where
the rule cannot fire.
- Each part's peak is normalised to 0.5. Level differences against a real
recording are therefore meaningless; pitch and timing are not.
- A measure whose voices do not sum to the bar length is reported as a warning
  and listed in `render.json` under `measure_problems`. The reader does not
  repair it: a short or long bar shifts every later note, so it must be fixed
  in the MusicXML.

The renderer measures **score content**, not instrument sound. Run
`compare.py check` on a rendered part and its events CSV to get the ceiling —
what the detector recovers from a clean render. If the ceiling is about 1.0, a
lower score against the recording is the transcription's fault. See
[Tune a score without Dorico](usage.md#tune-a-score-without-dorico).
