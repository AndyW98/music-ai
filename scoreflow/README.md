# Scoreflow CPU baseline

Run from the checkout with the existing requirements. Both commands work offline.
This milestone evaluates supplied pitched events. Audio-to-MIDI model inference
is a later step.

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

Evaluate accepts .mid, .midi and CSV on either side. CSV uses the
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
