# Scoreflow performance transcription and evaluation

Run from the checkout. Evaluation and diagnostics use the existing requirements.
Transcription needs the selected optional model provisioned locally.

## Audio to performance MIDI

Use an interpreter with the repository dependencies and one engine at a time.
The tested [Basic Pitch](https://github.com/spotify/basic-pitch) configuration
uses 0.4.0 with ONNX Runtime on CPU. The tested [dettato](https://github.com/kobimusic/dettato)
configuration uses 2.0.1 with PyTorch. Supply a local weights folder containing
`dettato`, `dettato-evidence`, `dettato-grouper` and `dettato-drums`, each with
`config.json` and `model.safetensors`. Use trusted artifacts and retain their
licences. Scoreflow records hashes and does not fetch missing weights.

```powershell
python -m scoreflow transcribe take.wav --run take-basic --engine basic-pitch
python -m scoreflow transcribe take.wav --run take-det --engine dettato --models-dir D:\Models --device auto
python -m scoreflow benchmark runs/take-basic/pass-001/performance.json runs/take-det/pass-001/performance.json
```

Use a fresh run name for each invocation. Supported input formats depend on
libsndfile. Start with a WAV. Optional `--start-s` and `--end-s` select an
excerpt in seconds. Predictions start at the excerpt origin. Use the same
origin for labels. The JSON records the original range, input and weight
hashes, timing, process peak memory, CUDA allocation where applicable, tracks
and performed notes. The MIDI file retains performance timing, including
overlapping notes and separate percussion. Basic Pitch uses a single track
and scales activation to velocity. It uses onset 0.5, frame 0.3 and minimum
length 58 ms. Neither engine uses the skill's notation cleanup.

Dettato supports `--device cpu` and `--device cuda`. Auto checks CUDA and
retries inference on CPU after a CUDA runtime error. A model load failure
may require an explicit CPU retry. The current scope is `--separation none`
and `--until midi`. For already separated material supply each stem individually.

Benchmark checks identical input hashes and writes a new JSON report under
`outputs/`. Agreement F1 measures shared pitched events. Add `--truth labels.csv`
for independent accuracy, including note ends when available. Measure drums
separately. A Basic Pitch detection caused by percussion still counts as a
pitched prediction. Use the same input and timing window for both engines.
Use `evaluate` on a performance JSON file for the detailed labeled report.

## Diagnostics and event evaluation

```powershell
.\.venv\Scripts\python.exe -m scoreflow doctor --device cpu
.\.venv\Scripts\python.exe -m scoreflow evaluate prediction.mid --truth labels.csv --group-by part
```

Doctor prints JSON. Auto mode tries a small Torch CUDA operation and reports
the reason for CPU fallback. Explicit `--device cuda` requires that operation
to succeed. Optional package versions and executable paths are inventory only.
Use `--models-dir PATH` to compute local file hashes for comparison with trusted
digests. Use `--probe-pdf` to request a one-bar MuseScore export with a 45-second
timeout. Override the executable with `--musescore PATH`. A probe failure leaves
the CPU results in the JSON. No model is acquired or loaded.

Evaluate accepts performance JSON, .mid, .midi and CSV on either side. CSV uses the
[existing event map format](../docs/usage.md#locate-events-in-the-score).
Supply time_s and pitch, plus duration_s for end scoring and part for grouping.
Use seconds from the same origin. MIDI tempo changes are applied and drum tracks
are excluded. Supply pitched events only in CSV. A header-only prediction scores
zero against nonempty truth. Empty truth is rejected.

The pooled score matches simultaneous events one-to-one. Part scoring additionally
requires matching labels (MIDI instrument name or Track N) and combines counts
across all parts, including extra and absent parts. Use `--latency-s 0.1` only
for a known 100 ms prediction delay. No automatic fitting is performed.
The [existing note metrics](../docs/how-it-works.md#6-measuring) use 50 ms and
50 cents, with optional end tolerance of 20% of reference length (50 ms floor).
Missing durations disable end scoring for the affected scope.

Each run prints the Markdown path in a fresh folder under `outputs/` or
`--output PATH`. JSON alongside it preserves full precision and event counts.
Exit status 2 indicates an input or required check failure. Run the controls
with `.\.venv\Scripts\python.exe -m pytest tests/scoreflow`.
