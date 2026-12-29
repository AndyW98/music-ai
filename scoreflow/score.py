"""Write a readable score from a saved performance. No inference is run."""

import itertools
import json
from pathlib import Path

from .export import write_score
from .notation import quantize
from .transcribe import digest


def load_notes(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    try:
        return [dict(id=int(n["id"]), track=int(n["track"]), part=str(n["part"]),
                     is_drum=bool(n["is_drum"]), start_s=float(n["start_s"]),
                     end_s=float(n["end_s"]), pitch=float(n["pitch"]),
                     velocity=int(n["velocity"])) for n in data["notes"]]
    except (KeyError, TypeError) as exc:
        raise ValueError("Expected Scoreflow performance JSON") from exc


def next_folder(root):
    root.mkdir(parents=True, exist_ok=True)
    for number in itertools.count(1):
        folder = root / f"score-{number:03d}"
        try:
            folder.mkdir()
        except FileExistsError:
            continue
        return folder


def report_lines(title, source, rhythm, given):
    grid = {1/3: "1/3", .125: "1/8", .25: "1/4", .5: "1/2", 1.: "1"}[rhythm["grid_q"]]
    count = rhythm["triplet_beats"]
    mixed = f", with triplets in {count} beat{'s' * (count != 1)}" if count else ""
    choices = [("Tempo", f"{round(rhythm['qpm'], 2):g} BPM", given["qpm"]),
               ("First beat", f"{rhythm['phase_s']:.3f} s", given["phase_s"]),
               ("Meter", rhythm["meter"], given["meter"]),
               ("Key", rhythm["key"], given["key"]),
               ("Pickup", f"{rhythm['pickup_q']:g} quarters", given["pickup_q"]),
               ("Grid", f"{grid} quarter{mixed}", given["grid"])]
    rivals = ", ".join(f"{bpm:g}" for bpm in rhythm["tempo_candidates"]) or "none"
    warning = [] if given["phase_s"] else [
        "Bar lines are assumed to start at the first detected beat. If they fall on the",
        "wrong beat, pass --phase-s with the time of a true downbeat.", ""]
    return [f"# {title}", "", f"Source {source}. {rhythm['bars']} bars.", "",
            "| Setting | Value | Origin |", "|---|---|---|",
            *(f"| {name} | {value} | {'Given' if fixed else 'Estimated'} |"
              for name, value, fixed in choices), "",
            f"Tempo candidates in BPM, strongest first: {rivals}.", "",
            *warning,
            f"- {rhythm['pitched_inputs']} pitched notes read",
            f"- {rhythm['merged_unisons']} merged with the same pitch and written attack",
            f"- {rhythm['drums_excluded']} percussion notes left out of the score", "",
            "Check estimated settings by ear before editing. Written notes link to performed",
            "note ids in events.csv, whose times follow the constant score tempo."]


def score_performance(args):
    notes = load_notes(args.performance)
    fingerprint = digest(args.performance)
    # Quantize first so that a rejected request leaves no folder behind.
    parts, lengths, rhythm = quantize(notes, args)
    title = args.title or args.performance.stem
    options = {name: getattr(args, name) for name in
               ("qpm", "phase_s", "meter", "key", "pickup_q", "grid", "layout", "reduce")}
    given = {name: value not in (None, "auto") for name, value in options.items()}
    folder = next_folder(args.output or args.performance.parent)
    write_score(folder, title, parts, lengths, rhythm, args.layout == "piano")
    data = dict(title=title, source=args.performance.name, sha256=fingerprint,
                options=options, rhythm=rhythm)
    (folder / "score.json").write_text(json.dumps(data, indent=2, allow_nan=False),
                                       encoding="utf-8")
    report = folder / "report.md"
    report.write_text("\n".join(report_lines(title, args.performance.name, rhythm, given)) + "\n",
                      encoding="utf-8")
    return report
