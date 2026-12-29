# Scoreflow milestones and implementation plan

The goal is to turn a local recording into a readable, editable score with an auditable link from written notes back to the performance. Keep original recordings, performance MIDI and existing notation projects intact. See the [technical design](local-songscription.md) for the model and licence review and [command guide](../scoreflow/README.md) for runnable examples.

| Milestone | Status | Deliverable |
|---|---|---|
| 1. CPU baseline | Implemented in `116b874` | Offline diagnostics and event scoring |
| 2. Performance MIDI | Implemented in `2494c66` | Two local engines and paired reports |
| 3. Readable scores | Implemented. Review of the six saved performances remains | Measured MusicXML, score MIDI, PDF and event maps |
| 4. Mixed recordings | Implemented. Evaluation with real separated stems remains | Compare full mixes and verified stems |
| 5. Piano evaluation | Implemented. Rubato is the recommended option for solo piano | Decide whether a piano specialist earns its maintenance cost |

## 1. Establish trustworthy measurements

Run `python -m scoreflow doctor --device cpu` to inventory dependencies. Use `evaluate` to compare MIDI or CSV to independently labeled events. Keep exact track labels for part-aware scoring and report extra and missing parts. Preserve empty-prediction behavior and require a nonempty answer key. The synthetic 14-note control must stay at 14/14. Exercise chords, latency, note ends and file collisions. The installed MuseScore executable was discovered but its PDF probe timed out on the development machine.

## 2. Separate performance from notation

Run `transcribe` twice with distinct run names and explicit engines. Retain raw events, timing, hashes, device and model version. Check identical audio fingerprints with `benchmark`. Use CPU Basic Pitch as the baseline and test dettato on CPU and CUDA. Keep inference offline with pre-provisioned weights.

Six complete recordings produced twelve MIDI files. Each reopened with the expected note count. Four additional two-part synthetic mixes had known event maps. Mean onset/pitch F1 was 0.825 for Basic Pitch and 0.979 for dettato. Including ends gave 0.679 and 0.922. These numbers measure recovery of the rendered notes. The original performances still lack independent labels. Review false percussion hits and track leakage before relying on instrument assignments.

## 3. Produce readable scores

1. Load each saved performance JSON without running inference. Estimate quarter tempo, phase, meter and key from attacks and durations. Record alternatives and accept manual overrides, including pickup length.
2. Quantize to a musical grid. Keep performed times in the source. Group chords, assign voices for unequal releases, and support both track layouts and a piano grand staff. Document any reduction and retain source IDs for every mapped event.
3. Export score-partwise MusicXML, score MIDI and a bar/beat map from the same events. Check each voice length, chord cursor, cross-bar tie, spelling, pickup and clef. Count percussion exclusions and merged attacks.
4. Render PDF locally with MuseScore or optional Verovio. Keep XML and MIDI available if engraving fails. Review opening, dense and ending systems. Compare correction counts against direct MIDI import where available.
5. Exercise all six saved performances. Require successful XML and MIDI round trips on supported fixtures, readable pages and a report of unresolved musical decisions. Keep machine validity and human playability separate. Measure variable tempo, tuplets and hand crossings as follow-up cases before generalizing.

Notation measured alone, from exact performed notes of 17 piano excerpts, each played steadily and with a tempo drifting by about 9%. Values are means for eight excerpts used while tuning, then nine held out. "Before" had one tempo, bar lines from the first beat and a hand split at middle C.

| Notation | Steady attacks F1 | Steady edits per 100 | Drifting attacks F1 | Drifting edits per 100 |
|---|---:|---:|---:|---:|
| Before | 0.97, 0.89 | 39, 40 | 0.51, 0.47 | 72, 72 |
| MuseScore 3 direct MIDI import | 0.96, 0.87 | 38, 47 | 0.95, 0.80 | 38, 51 |
| Now | 0.97, 0.98 | 28, 24 | 0.99, 0.90 | 27, 31 |

Position in the bar is right for only 44-67% of notes, so bar lines remain the weakest estimate. Compound time is the other known gap. The held-out drop to 0.90 comes from one hymn whose meter is misread.

## 4. Evaluate source separation

Start with supplied stems in a new run. Verify source ID, length, lag and summed-waveform correlation. Add optional Studio HTDemucs handoff using an explicit separation group. Compare direct inference, oracle stems and estimated stems over identical ranges. Count duplicates and cross-track leakage. Keep the direct route unless a class gains at least 0.03 absolute part-aware F1 with no increase in duplicates. Never combine both routes blindly.

First result, with Basic Pitch on four generated three-part mixes and their exact stems. Stems raised onset/pitch F1 from 0.55-0.56 to 0.60-0.62, and F1 with ends from 0.41-0.44 to 0.59-0.61. They also gave 11-12 cross-track duplicates per piece, so the direct route stays the default.

First real recording, a mix of voice and instruments under three minutes long, separated with Spleeter because Studio was unavailable. The stems passed the sum check (correlation 1.000). There are no labels, so accuracy is unknown. Direct inference gave 2,102 notes and the stems 2,761, with 95 cross-track duplicates and 0.61 agreement F1 between the routes. About a third of the notes in the "other" stem start together with a lower note at an overtone interval, so many may be false. The estimated 92.01 BPM matches the drum stem, which was not used for the estimate. Studio HTDemucs stems have not been tried.

## 5. Decide on a piano specialist

Run Rubato separately on the same labeled piano excerpts using a local CPU worker. Review its checkpoint terms first. Compare it against the shared notation pipeline using attacks, ends, staff assignment, bar structure, readability and time to edit. Try Transkun only if performance recovery remains the limiting factor. Keep optional model environments separate from the core CLI.

First result, on eight 11-19 s excerpts from six works by Mozart, Joplin, Chopin, Robert Schumann and Clara Schumann. Each was played by a sampled piano twice, once steadily and once with the tempo drifting by about 9%, both with 8 ms attack jitter. Values are means over the eight excerpts.

| Route | Playing | Attacks F1 | Staff | Bar position | Edits per 100 notes |
|---|---|---:|---:|---:|---:|
| Basic Pitch, shared notation | Steady | 0.82 | 76% | 41% | 82 |
| Rubato notes, shared notation | Steady | 0.96 | 77% | 41% | 55 |
| Rubato score | Steady | 0.88 | 83% | 79% | 28 |
| Basic Pitch, shared notation | Drifting | 0.43 | 72% | 23% | 106 |
| Rubato notes, shared notation | Drifting | 0.49 | 78% | 13% | 91 |
| Rubato score | Drifting | 0.90 | 97% | 77% | 17 |

Decision. Recommend Rubato's own score for solo piano, as an opt-in engine in its own environment. Keep the shared notation for everything else. Rubato took about 20 s per excerpt for both of its modes on four CPU cores. It failed on both versions of the Dichterliebe accompaniment, with 106 and 86 edits, so its scores still need review. These are published works, which Rubato may have seen in training, and the sound is synthetic. Edits are counted differences, not editing time. This is below the bar for changing a default, given under release checks. Transkun is not needed, because recovering the notes is not the limiting factor.

The table predates tempo following. With it, the drifting rows of the shared notation become 0.81 attacks F1 and 84 edits from Basic Pitch, and 0.97 and 60 from Rubato's notes. The steady rows become 84 and 44 edits. Rubato's own score still needs the fewest edits.

## Release checks

- Run `python -m pytest tests/scoreflow` during development and `python -m pytest` before publishing changes. Generate synthetic fixtures in temporary directories. Keep CI independent of weights, GPUs and external services.
- Store recordings, private labels, generated files and model caches under ignored run, output or work folders. Each pass gets a distinct destination. Keep comparisons reproducible with settings and input hashes.
- Before changing the default, evaluate at least 24 independently labeled excerpts from 12 recordings. Require a 0.05 macro F1 gain, 0.03 gain with ends, no class regression greater than 0.02 and at least 20% fewer correction edits at equal coverage. Apply the uncertainty checks in the technical design.
