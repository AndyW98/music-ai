# Research findings, audio rhythm design, and real-world benchmarking

This document summarizes the primary MIR and music-theory sources guiding
Scoreflow's audio rhythmic analysis (`scoreflow/audio_rhythm.py`), audio+MIDI
fusion (`scoreflow/rhythm.py`), real-world evaluation suite
(`scoreflow/eval_suite.py`), and multi-model ensemble (`scoreflow/ensemble.py`).

## 1. Audio-based beat, meter and downbeat detection

Scoreflow's core audio rhythm analyzer (`scoreflow/audio_rhythm.py`) uses only
the repository's existing scientific stack (`numpy`, `scipy`, `soundfile`) so it
runs deterministically on CPU across Windows and Linux on Python 3.12–3.14
without heavyweight compiled dependencies (note that `madmom` lacks Python 3.12+
/ NumPy 2 support on PyPI and `librosa` adds `numba`/`llvmlite` installation
risk across newer Python releases).

| Technique | Implementation in Scoreflow | Primary source |
|---|---|---|
| Log-filtered SuperFlux onset strength | 84-bin semitone triangular filterbank (C1–B7), $\log(1 + 100 S)$, 3-bin frequency max-filter before lag-2 half-wave rectified difference to suppress vibrato | Böck & Widmer, *Maximum Filter Vibrato Suppression for Onset Detection*, DAFx 2013 ([PDF](https://phenicx.upf.edu/system/files/publications/Boeck_DAFx-13.pdf)) |
| Linear acoustic energy flux & multi-band accents | Parallel un-logged spectral flux + bass-band (C1–B3) flux/energy + high-band flux, preserving real dynamic contrast that log compression flattens | Klapuri, Eronen & Astola, *Analysis of the Meter of Acoustic Musical Signals*, IEEE TASLP 2006 ([PDF](https://www.iro.umontreal.ca/~pift6080/H09/documents/papers/klapuri_meter.pdf)) |
| 6D Tonnetz Harmonic Change Detection Function (HCDF) | 12-bin chromagram folded across 7 octaves, projected onto Euler's 6D Tonnetz (fifths, minor thirds, major thirds), Gaussian-smoothed ($\sigma = 80\text{ ms}$), Euclidean frame difference | Harte, Sandler & Gasser, *Detecting Harmonic Change in Musical Audio*, ACM AMCMM 2006 ([PDF](https://www.ofai.at/papers/oefai-tr-2006-13.pdf)) |
| Hybrid Fourier + autocorrelation tempogram & PLP | High-resolution zero-padded global FFT + windowed complex Fourier tempogram multiplied with biased autocorrelation to suppress both $2\times$ harmonics and $0.5\times$ subharmonics; overlap-added optimal windowed sinusoids for Predominant Local Pulse | Grosche & Müller, *Extracting Predominant Local Pulse Information from Music Recordings*, IEEE TASLP 2011 ([FMP notebook](https://www.audiolabs-erlangen.de/resources/MIR/FMP/C6/C6S3_PredominantLocalPulse.html)) |
| Dynamic programming beat tracking & rubato | Viterbi DP over 10 ms beat activation (`onset + energy + PLP + bass`) with quadratic log-tempo transition cost (±35% tempo range) and onset-peak phase refinement | Ellis, *Beat Tracking by Dynamic Programming*, Journal of New Music Research 2007 ([ResearchGate](https://www.researchgate.net/publication/249816846_Beat_Tracking_by_Dynamic_Programming)) |
| Half-time / double-time & harmonic cadence disambiguation | Explicit evaluation of $\{0.5\times, 0.75\times, 1\times, 4/3\times, 1.5\times, 2\times\}$ tempo relatives using onset-peak grid `misfit`, beat alternation ratio, median IOI, and gentle tactus prior | Moelants, *Preferred Tempo Reconsidered*, ICMPC 2002; Kim & Lee, *Reducing Octave Errors in Tempo Estimation by Employing Harmonic Content Changes*, 2014 |
| Metrical grouping & compound vs simple meter | Bar-boundary non-crossing rate, beat-synchronous chroma self-similarity, downbeat harmonic change, compound `6/8` midpoint (`+1.5` quarters) vs simple `3/4` (`+1.0, +2.0`), and offbeat phase centroid for swing recognition | Lerdahl & Jackendoff, *A Generative Theory of Tonal Music*, 1983; Temperley, *The Cognition of Basic Musical Structures*, 2001; [Open Music Theory](https://viva.pressbooks.pub/openmusictheory/) |
| Optional neural beat/downbeat tracker | Opt-in `--beat-tracker beat-this` backend dynamically importing `beat_this` when locally installed (never required or auto-downloaded) | Foscarin, Schlüter & Widmer, *Beat This! Accurate Beat Tracking Without DBN Postprocessing*, ISMIR 2024 ([arXiv:2407.21658](https://arxiv.org/abs/2407.21658), [GitHub](https://github.com/CPJKU/beat_this), MIT code/weights) |

### Audio + MIDI fusion and polyphony normalization

When a transcription engine outputs uniform note velocities (e.g., flat `velocity=70`),
`scoreflow/rhythm.py` matches compact attack-only acoustic loudness peaks extracted
from the waveform against detected note onsets and normalizes by simultaneous
chord polyphony ($N^{0.72}$, motivated by Parseval energy scaling across
simultaneous voices) so a soft three-note chord does not masquerade as a louder
accent than a single accented downbeat note. Audio meter and downbeat scores are
only fused with MIDI structural scores when the audio tempo agrees with the chosen
beat grid (within ±5%). Manual flags (`--qpm`, `--phase-s`, `--meter`, `--key`,
`--pickup-q`, `--beats`, `--tempo steady`) always take precedence and receive
`1.0` confidence.

## 2. Real-world benchmark datasets and licensing

Synthetic drills (`tests/notation_benchmark.py` and `tests/audio_rhythm_benchmark.py`)
isolate quantization and DSP behavior offline, **not** end-to-end accuracy on real
acoustic recordings. Real-world benchmarking uses `python -m scoreflow eval-suite`
on user-provisioned datasets with strict composition-level separation between
`dev` and `held_out` splits (enforced by `validate_manifest()`).

| Dataset | License | Commercial use | Modalities provided | Written score reference? | Recommended Scoreflow role | Source |
|---|---|---:|---|---|---|---|
| **ASAP v1.1** | CC BY-NC-SA 4.0 (audio via MAESTRO v2, CC BY-NC-SA 4.0) | No | Audio (519), performance MIDI (1,067), MusicXML & score MIDI (222), beat/downbeat/meter/key TSV & JSON | **Yes (MusicXML + quantized MIDI)** | **Primary end-to-end audio-to-sheet-music benchmark** (group splits by `(composer, title)`) | [GitHub](https://github.com/fosfrancesco/asap-dataset) |
| **MAESTRO v3.0.0** | CC BY-NC-SA 4.0 | No | Disklavier WAV (~200 h) + ~3 ms aligned MIDI with sustain/sostenuto/una corda pedals | No | Solo piano performance MIDI accuracy, offset & pedal evaluation (`validation`→`dev`, `test`→`held_out`) | [Magenta](https://magenta.withgoogle.com/datasets/maestro) |
| **MAPS** | Non-commercial research only | No | 270 piano pieces (60 real Disklavier `ENSTDkCl`/`ENSTDkAm`, 210 synthetic) + aligned MIDI | No | Classic solo piano transcription benchmark (hold out real Disklavier subsets) | Emiya et al., IEEE TASLP 2010 |
| **MusicNet** | CC BY 4.0 (recordings CC / Public Domain) | Yes (check per-track provenance) | 330 classical chamber recordings (11 instruments, 34 h), aligned note/metrical CSV + reference MIDI | Partial (metrical positions & source MIDI; ~4% DTW error) | Multi-instrument acoustic chamber transcription benchmark (prefer MusicNet-EM refined labels where available) | [Zenodo 5120004](https://zenodo.org/records/5120004) |
| **GiantMIDI-Piano** | CC BY 4.0 (MIDI; audio not redistributed) | Yes (MIDI only) | 10,855 machine-transcribed classical piano MIDI files | No (auto-transcribed, not ground truth) | Symbolic corpus analysis only — **do not use as independent transcription ground truth** | [GitHub](https://github.com/bytedance/GiantMIDI-Piano) |
| **Slakh2100** | CC BY 4.0 | Yes | 2,100 synthesized multi-instrument mixes + isolated stems + aligned multi-track MIDI | No (synthesized MIDI only) | Multi-instrument transcription, stem-separation and cross-track leakage benchmarking | [slakh.com](http://www.slakh.com/) |

### Running real-world evaluation

```bash
# Inspect dataset metadata and licenses
python -m scoreflow datasets

# Build a composition-disjoint dev / held_out manifest from a local ASAP checkout
python -m scoreflow datasets --build asap --source /path/to/asap-dataset --require-audio --manifest-out work/asap-manifest.json

# Run evaluation strictly on dev during iteration, then once on held_out for final reporting
python -m scoreflow eval-suite work/asap-manifest.json --split dev --beat-tracker auto
python -m scoreflow eval-suite work/asap-manifest.json --split held_out --beat-tracker auto
```

Each run writes `outputs/eval-suite-NNN/suite-report.md` and `suite-report.json`
reporting onset/pitch precision/recall/F1, offset F1, missing/phantom notes,
octave errors, cross-track duplicates, beat & downbeat F1, exact/octave tempo
accuracy, meter accuracy, written rhythm/duration/bar-position/staff/spelling
accuracy, estimated edits per 100 notes, strict MusicXML F1, runtime, real-time
factor, and peak process memory.

## 3. Multi-model ensemble (`scoreflow/ensemble.py`)

When multiple transcription engines have been run on the same recording
(verified by identical audio SHA-256), `python -m scoreflow ensemble` aligns
compatible pitched events via Hungarian matching (`scipy.optimize.linear_sum_assignment`
within ±50 ms and ±50 cents), assigns instrument-aware weights (`piano`, `vocals`,
`drums`, `general`), computes calibrated note confidence, flags suspected
overtone/octave phantoms (`+12`, `+19`, `+24` semitones above a stronger consensus
note at the same onset) and overlapping cross-track leakage duplicates while
preserving genuine rapid repeated notes, and retains low-confidence notes in
`uncertain_notes` for review.

## 4. Music theory, harmonic intelligence, and spelling (`scoreflow/harmony.py`, `scoreflow/spelling.py`)

| Technique | Implementation in Scoreflow | Primary source |
|---|---|---|
| Key profiles & modulation HMM | Blended Krumhansl–Kessler & Temperley Kostka–Payne pitch-class profiles with 2-bar Viterbi HMM whose transition penalty scales with circle-of-fifths distance | Krumhansl, *Cognitive Foundations of Musical Pitch*, 1990; Temperley, *A Bayesian Approach to Key-Finding*, 1999 ([PDF](https://davidtemperley.com/wp-content/uploads/2015/11/temperley-mp99.pdf)) |
| Chord & inversion recognition | 11 chord qualities (major, minor, diminished, augmented, dominant 7, major 7, minor 7, half-diminished 7, diminished 7, sus4, sus2) over half-bar/bar segments with functional fifth-motion Viterbi smoothing, bass inversion tracking, and cross-root confidence calibration | Sheh & Ellis, *Chord Segmentation and Recognition using EM-Trained HMMs*, ISMIR 2003; [Open Music Theory — Harmony](https://viva.pressbooks.pub/openmusictheory/) |
| Chord-aware & motif-consistent spelling | Line-of-fifths chord spelling (`_spell_in_chord`) applied to chord tones on confident harmonies (correctly distinguishing secondary dominants like E major → `G♯` from borrowed `♭VI` `A♭` major → `A♭`/`E♭`) while protecting diatonic scale tones and chromatic voice-leading resolutions, plus 4-note repeated-motif spelling unification | Chew & Chen, *Real-Time Pitch Spelling Using the Spiral Array*, Computer Music Journal 2005; Meredith, *The ps13 Pitch Spelling Algorithm*, Journal of New Music Research 2006 |
| Non-destructive harmonic confidence | Attaches `harmonic_confidence` and `harmonic_role` (`chord_tone`, `diatonic`, `passing_or_neighbor`, `chromatic`) to every note without deleting legitimate chromatic, dissonant, or unconventional notes | Temperley, *The Cognition of Basic Musical Structures*, MIT Press 2001 |
| Ornaments, phrases & motifs | Short stepwise grace-note candidate detection (≤ 75 ms), rest + V→I cadential phrase segmentation, and recurring melodic motif indexing | Elaine Gould, *Behind Bars*, Faber Music 2011 |

## 5. Piano-specific analysis and playability modes (`scoreflow/piano.py`, `scoreflow/hands.py`)

- **Sustain pedal estimation (`estimate_sustain_pedal`)**: Detects staggered note attacks sharing synchronized damper release boundaries and sustained bass anchors, breaking pedal spans cleanly on detected harmonic changes so harmonies do not blur across chord roots.
- **Arpeggio vs block-chord classification (`classify_arpeggios`)**: Separates simultaneous rolled chords (≤ 45 ms) from deliberate monotonic overlapping cascades (45–160 ms per step).
- **Hand assignment & crossing continuity (`split_hands`)**: Dynamic programming over a moving split point with a steeper penalty above a tenth (> 16 semitones) plus a voice-continuity pass allowing brief melodic hand crossings without jagged staff jumps.
- **Three piano notation modes (`--piano-mode`)**:
  - `faithful` (default): exact quantized sounding durations and voices.
  - `balanced`: trims pedal-sustained inner arpeggio tails back to key-release / next-attack boundaries while preserving bass anchors and marking sustain pedal (`--pedal`).
  - `simplified`: enforces practical single-hand spans (≤ 14 semitones, preserving top melody and lowest bass) and single-voice chords per staff for accessible sight-reading.

## 6. Professional MusicXML 4.0 engraving (`scoreflow/export.py`)

Engraving rules follow Elaine Gould's *Behind Bars*, [Open Music Theory](https://viva.pressbooks.pub/openmusictheory/), the [MusicXML 4.0 Specification](https://www.w3.org/2021/06/musicxml40/), and Dorico/MuseScore layout conventions:

- **Layout defaults & system breaks**: MusicXML 4.0 `<defaults>` (`<scaling>`, `<system-layout>`, `<staff-layout>`) plus automatic 4-bar `<print new-system="yes"/>` on longer scores (≥ 8 bars).
- **Explicit & cautionary accidentals**: Tracks active accidental state per `(staff, step, octave)` within each bar against the key signature, emitting explicit `<accidental>` marks and `<accidental cautionary="yes">` in the following bar when a previously altered pitch returns to the key signature.
- **Stem direction**: Unified stems across beamed groups based on the farthest note from the staff middle line, and opposing stems (up for voice 1, down for voice 2+) in polyphonic staves.
- **Beat-hierarchy rhythm splitting**: Preserves the standard untied half note starting on beat 2 in 3/4 (Gould) while splitting beat-2 half notes across the middle of the bar in 4/4.
- **Mid-piece clef changes**: Automatically inserts treble/bass `<clef>` changes on sustained high left-hand or low right-hand passages (≥ 2 consecutive bars) to avoid dense ledger lines.
- **Expressive markings**: Optional chord symbols (`<harmony>` via `--chords`), sustain pedal (`<pedal>` via `--pedal`), phrase-level `<dynamics>` when velocity range spans ≥ 20 MIDI units, and `<staccato/>` on detached short attacks.

## 7. Polyphonic automatic verification and correction (`scoreflow/correct.py`)

Because `compare.py` uses a monophonic YIN pitch tracker, polyphonic recordings (such as piano) require multi-pitch verification before applying automatic edits:

- `compare_polyphonic_audio` synthesizes the generated MusicXML score via `compare.render_score` + `compare.synthesize`, computes aligned 84-bin semitone (C1–B7) log-magnitude spectrograms and 12-bin chromagrams for both original recording and rendered score, and evaluates semitone cosine similarity, chroma cosine similarity, per-note fundamental+overtone support, octave dominance, and residual missing-note energy.
- `refine_score` (`python -m scoreflow refine AUDIO PERFORMANCE`) runs iterative candidate corrections (octave repair, unsupported phantom pruning, strong missing-fundamental recovery), re-scoring and re-rendering each candidate and retaining changes **only** when they strictly improve the independent polyphonic verification score against the untouched original recording.
- Every iteration is saved in an immutable `revision-NNN/` directory alongside `history.json` and `correction-report.md`; `python -m scoreflow rollback REFINE_DIR --to revision-000` restores any earlier revision without deleting later work.

## 8. Web review and correction workflow (`scoreflow/web/`)

The stdlib-only local browser UI exposes per-note confidence cues on the piano roll and note table, immutable manual note editing (`POST /api/runs/<name>/<pass>/edit`, writing a brand-new `pass-NNN` while preserving originals byte-for-byte), uncertain measure badges (`measure_confidence`), one-click alternative tempo interpretation buttons (`tempo_candidates`), Web Audio measure-range looping alongside original recording playback, piano mode / chord symbol / pedal controls, and one-click polyphonic auto-refinement with live progress and before-and-after verification reports.
