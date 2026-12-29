# Scoreflow milestones and implementation plan

The goal is to turn a local recording into a readable, editable score with an auditable link from written notes back to the performance. Keep original recordings, performance MIDI and existing notation projects intact. See the [technical design](local-songscription.md) for the model and licence review and [command guide](../scoreflow/README.md) for runnable examples.

| Milestone | Status at the initial notation checkpoint | Deliverable |
|---|---|---|
| 1. CPU baseline | Implemented in `116b874` | Offline diagnostics and event scoring |
| 2. Performance MIDI | Implemented in `2494c66` | Two local engines and paired reports |
| 3. Readable scores | In progress. `score` command, PDF export and tests added, review of saved performances remains | Measured MusicXML, score MIDI, PDF and event maps |
| 4. Mixed recordings | In progress. Verified stems and leakage counts added, Studio handoff and evaluation on real recordings remain | Compare full mixes and verified stems |
| 5. Piano evaluation | Planned | Decide whether a piano specialist earns its maintenance cost |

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

## 4. Evaluate source separation

Start with supplied stems in a new run. Verify source ID, length, lag and summed-waveform correlation. Add optional Studio HTDemucs handoff using an explicit separation group. Compare direct inference, oracle stems and estimated stems over identical ranges. Count duplicates and cross-track leakage. Keep the direct route unless a class gains at least 0.03 absolute part-aware F1 with no increase in duplicates. Never combine both routes blindly.

## 5. Decide on a piano specialist

Run Rubato separately on the same labeled piano excerpts using a local CPU worker. Review its checkpoint terms first. Compare it against the shared notation pipeline using attacks, ends, staff assignment, bar structure, readability and time to edit. Try Transkun only if performance recovery remains the limiting factor. Keep optional model environments separate from the core CLI.

## Release checks

- Run `python -m pytest tests/scoreflow` during development and `python -m pytest` before publishing changes. Generate synthetic fixtures in temporary directories. Keep CI independent of weights, GPUs and external services.
- Store recordings, private labels, generated files and model caches under ignored run, output or work folders. Each pass gets a distinct destination. Keep comparisons reproducible with settings and input hashes.
- Before changing the default, evaluate at least 24 independently labeled excerpts from 12 recordings. Require a 0.05 macro F1 gain, 0.03 gain with ends, no class regression greater than 0.02 and at least 20% fewer correction edits at equal coverage. Apply the uncertainty checks in the technical design.
