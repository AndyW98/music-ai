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
