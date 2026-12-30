# Measuring written rhythm and readability

Run `python -m tests.notation_benchmark` from the repository root with the
development requirements installed. No audio models are required.

Each seed creates 18 eight-bar drills combining 3/4, 4/4 and 6/8, tempos of
72, 100 and 140 quarter notes per minute, and onset jitter up to 15 or 45 ms.
The generator also adds chord spread, short releases and rests. Downbeats have
consistent velocity accents. In 6/8 the second dotted-quarter beat also gets a
smaller accent. This makes bar detection easier than in many recordings.

The benchmark rereads MusicXML and counts exact matches once per note,
including tied durations. F1 is twice the match count divided by the total
number of reference and written notes. Each column adds one requirement.
Beat means position within the measure. A wrong meter can still match some
positions, so the table reports meter separately for automatic runs.

| Input and settings | Pitch and onset | + Duration | + Beat | Meter detected |
|---|---:|---:|---:|---:|
| Development set, 1,357 notes, automatic before these meter changes | 55.02% | 44.02% | 41.29% | 8/18 |
| Development set, automatic after changes | 92.11% | 86.37% | 86.00% | 17/18 |
| Second seed, 1,350 notes, automatic | 91.50% | 86.30% | 85.93% | 17/18 |
| Second seed, equal velocities (previous MIDI-only baseline) | 65.53% | 54.47% | 48.91% | 9/18 |
| Second seed, equal velocities (improved MIDI structural + multi-tempo) | 87.38% | 81.14% | 70.01% | 14/18 |
| Second seed, equal velocities + synthesized audio DSP fusion (`tests/audio_rhythm_benchmark.py`) | 81.95% | 73.92% | 68.50% | 13/18 |
| Second seed, supplied tempo, meter and first beat, steady tempo | 98.41% | 96.48% | 96.48% | Supplied |
| Second seed, same supplied settings with legacy rounding | 99.37% | 95.52% | 95.52% | Supplied |

The historical row used the previous timing estimator and contextual quantizer.
The legacy switch only changes quantization. Seed 904 uses the same generator
as development seed 381, so it tests different examples under similar assumptions.
The drills supply the pitches directly. They cannot establish audio recognition
accuracy, hand assignment, spelling, or ease of sight-reading. For audio-only
synthetic progressions (9 pieces across 4/4, 3/4 and 6/8 at 76, 100 and 132 BPM),
run `python -m tests.audio_rhythm_benchmark` (audio-only DSP achieves 89.95%
beat F1, 87.72% downbeat F1, 7/9 exact tempo, 8/9 meter). To evaluate real
recordings, pair each with an independently reviewed score, use `eval-suite` or
`compare-scores`, and see [research and real-world benchmarking](research-and-benchmarks.md).

## How the notation rules apply

- [Open Music Theory on simple meter](https://viva.pressbooks.pub/openmusictheory/chapter/simple-meter-and-time-signatures/)
  explains how beams reveal the beat. The exporter groups pickup notes by
  counting back from the first full downbeat. In 4/4 it divides three beats
  of silence so the middle of the bar stays visible.
- [Compound meter](https://viva.pressbooks.pub/openmusictheory/chapter/compound-meters-and-time-signatures/)
  explains the two dotted-quarter beats of 6/8. The exporter shows the second
  pulse when a partial-bar note or rest starts at the bar line and spans it.
  A full-bar note can stay a dotted half.
- [Notating rhythm](https://viva.pressbooks.pub/openmusictheory/chapter/notating-rhythm/)
  explains why splitting a held note requires a tie while split rests remain
  separate. Compare the sound and the printed beat groups independently.
- [MusicXML 4.0 beam semantics](https://www.w3.org/2021/06/musicxml40/musicxml-reference/elements/beam/)
  define a separate beam per level. Mixed durations can need a forward or
  backward hook on an isolated sixteenth or thirty-second within a beam.

These are engraving defaults. Syncopation and expressive timing can make
other groupings more readable. The accent estimator requires at least six
regular strong attacks and checks the subdivision fit across the performance.
It can misinterpret repeated offbeat accents. If bar lines look displaced,
supply the time signature and first downbeat. Use a beat file for tempo changes.
