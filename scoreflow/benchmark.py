"""Compare two saved performances without treating predictions as ground truth."""

import json

import compare

from .evaluate import evaluate, load_events, score


def benchmark(first, second, truth, output):
    summaries, events = [], []
    for path in (first, second):
        rows = load_events(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data.get("sha256"), str) or not data["sha256"]:
            raise ValueError("Missing audio fingerprint")
        events.append(rows)
        summary = {k: data.get(k) for k in ("engine", "version", "device", "duration_s",
                   "sha256", "inference_s", "load_s", "peak_cuda_bytes", "peak_process_bytes")}
        summary.update(pitched=len(rows), drums=len(data["notes"]) - len(rows),
                       pitched_tracks=len({n["track"] for n in data["notes"] if not n["is_drum"]}))
        if truth:
            summary["accuracy"] = evaluate(path, truth)["pooled"]
        summaries.append(summary)
    if summaries[0]["sha256"] != summaries[1]["sha256"]:
        raise ValueError("Audio fingerprints differ")
    agreement = score(events[0], events[1], 0.)["onset_pitch"]["f1"]
    result = {"performances": summaries, "agreement_f1": agreement,
              "truth": truth.name if truth else None}
    folder = compare.new_folder(output, "benchmark-")
    path = folder / "benchmark.json"
    path.write_text(json.dumps(result, indent=2, allow_nan=False), encoding="utf-8")
    return path
