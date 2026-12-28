"""Compare absolute event times without fitting an offset to the answer key."""

import json
from math import isfinite
from pathlib import Path

import compare


def load_events(path):
    if path.suffix.lower() in (".mid", ".midi"):
        events = compare.midi_events(path)
    elif path.suffix.lower() == ".csv":
        events = compare.csv_events(path)
    elif path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        try:
            events = [{"time_s": float(n["start_s"]), "end_s": float(n["end_s"]),
                       "pitch": float(n["pitch"]), "part": n["part"]}
                      for n in data["notes"] if not n["is_drum"]]
            for event in events:
                if not (0 <= event["time_s"] < event["end_s"] < float("inf")
                        and 0 <= event["pitch"] <= 127 and isinstance(event["part"], str)):
                    raise ValueError("Invalid performance event")
        except (KeyError, TypeError) as exc:
            raise ValueError("Expected Scoreflow performance JSON") from exc
    else:
        raise ValueError("Expected .csv, .mid, .midi or performance JSON")
    return sorted(events, key=lambda row: (row["time_s"], row["pitch"]))


def score(truth, predictions, shift):
    # mir_eval requires positive intervals even in onset-only mode. When a
    # duration is unknown the placeholder cannot contribute to an end score.
    def notes(rows):
        return [compare.Note(row["time_s"], row["end_s"] or row["time_s"] + 1,
                             row["pitch"], 1., 1.) for row in rows]

    metrics = compare.note_scores(notes(truth), notes(predictions), shift)
    if any(row["end_s"] is None for rows in (truth, predictions) for row in rows):
        metrics["onset_pitch_offset"] = None
    return {"truth": len(truth), "predicted": len(predictions), **metrics}


def evaluate(prediction, truth, shift=0., by_part=False):
    if not isfinite(shift):
        raise ValueError("Latency must be finite")
    refs, estimates = load_events(truth), load_events(prediction)
    if not refs:
        raise ValueError("No pitched truth events")
    result = {"prediction_file": prediction.name, "truth_file": truth.name,
              "pooled": score(refs, estimates, shift)}
    if by_part:
        labels = {event["part"] for event in refs + estimates}
        if not all(labels):
            raise ValueError("Part scoring requires a part label on every event")
        result["parts"] = {
            name: score([e for e in refs if e["part"] == name],
                        [e for e in estimates if e["part"] == name], shift)
            for name in sorted(labels)
        }
        # Sum one-to-one matches before computing micro averages. Include
        # predicted-only parts in the denominator to penalize leakage.
        grouped = {}
        for key in ("onset_pitch", "onset_pitch_offset"):
            if result["pooled"][key] is None:
                grouped[key] = None
                continue
            hits = sum(round(p[key]["recall"] * p["truth"]) for p in result["parts"].values())
            grouped[key] = {"matched": hits, "precision": hits / len(estimates) if estimates else 0.,
                            "recall": hits / len(refs), "f1": 2 * hits / (len(refs) + len(estimates))}
        result["part_aware"] = grouped
    return result


def write_report(result, output):
    folder = compare.new_folder(Path(output), "evaluation-")
    lines = ["# Pitched event evaluation", "",
             f"Prediction {result['prediction_file']} against {result['truth_file']}.",
             f"Latency subtracted in seconds {result['pooled']['tolerances']['render_shift_s']}.",
             "MIDI percussion is excluded. Missing durations disable end scoring.", "",
             "| Scope | Precision | Recall | F1 | F1 with ends |", "|---|---:|---:|---:|---:|"]
    rows = [("Pooled", result["pooled"])]
    if "parts" in result:
        rows.append(("Part-aware", result["part_aware"]))
        rows.extend(result["parts"].items())
    for name, row in rows:
        score_row, ends = row["onset_pitch"], row["onset_pitch_offset"]
        end_score = "N/A" if ends is None else f"{ends['f1']:.3f}"
        label = name.replace("|", "&#124;").replace("\n", " ")
        lines.append(f"| {label} | {score_row['precision']:.3f} | {score_row['recall']:.3f} "
                     f"| {score_row['f1']:.3f} | {end_score} |")
    (folder / "evaluation.json").write_text(json.dumps(result, indent=2, allow_nan=False),
                                             encoding="utf-8")
    report = folder / "evaluation.md"
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report
