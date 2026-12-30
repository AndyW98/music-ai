"""Compare two saved performances without treating predictions as ground truth."""

import json

import compare

from .evaluate import evaluate, load_events, score


def count_duplicates(notes):
    """Notes repeated at the same pitch within 50 ms on another track, as leakage causes."""
    recent, count = {}, 0
    for n in sorted((n for n in notes if not n["is_drum"]), key=lambda n: n["start_s"]):
        heard = recent.setdefault(round(n["pitch"]), [])
        count += any(track != n["track"] and n["start_s"] - start <= .05 for track, start in heard)
        heard.append((n["track"], n["start_s"]))
        del heard[:-8]
    return count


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
                       pitched_tracks=len({n["track"] for n in data["notes"] if not n["is_drum"]}),
                       duplicates=count_duplicates(data["notes"]))
        if truth:
            labeled = all(event["part"] for event in load_events(truth))
            result = evaluate(path, truth, by_part=labeled)
            summary["accuracy"] = result["pooled"]
            if labeled:
                summary["part_aware"] = result["part_aware"]
                summary["part_f1"] = {name: part["onset_pitch"]["f1"]
                                      for name, part in result["parts"].items()}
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
