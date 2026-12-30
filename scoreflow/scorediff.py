"""Compare written scores with a correct score. Performance timing plays no part."""

from collections import Counter, defaultdict
import json
import xml.etree.ElementTree as ET

import compare

STEPS = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
NEAR = .05  # quarters


def read_score(path):
    """Return the written notes in quarters, and the number of printed notes and rests."""
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise ValueError(f"Cannot read MusicXML {path.name} ({exc})") from exc
    parts = root.findall("part")
    if root.tag != "score-partwise" or not parts:
        raise ValueError(f"{path.name} is not a score-partwise score")
    notes, symbols = [], 0
    for number, part in enumerate(parts):
        divisions, origin, open_ties = 1., 0., {}
        for measure in part.findall("measure"):
            cursor = last = top = 0.
            for item in measure:
                if item.tag == "attributes" and item.findtext("divisions"):
                    divisions = float(item.findtext("divisions"))
                length = float(item.findtext("duration") or 0) / divisions
                if item.tag == "backup":
                    cursor -= length
                elif item.tag == "forward":
                    cursor += length
                elif item.tag == "note" and item.find("grace") is None:
                    start = last if item.find("chord") is not None else cursor
                    last, cursor = start, max(cursor, start + length)
                    symbols += item.get("print-object") != "no"
                    pitch = item.find("pitch")
                    if pitch is None:
                        top = max(top, cursor)
                        continue
                    alter = round(float(pitch.findtext("alter") or 0))
                    octave = int(pitch.findtext("octave"))
                    midi = 12 * (octave + 1) + STEPS[pitch.findtext("step")] + alter
                    # Several staves come as one part or as one part each.
                    staff = number * 10 + int(item.findtext("staff") or 1)
                    ties = {tie.get("type") for tie in item.findall("tie")}
                    held = open_ties.pop((staff, midi), None) if "stop" in ties else None
                    if held is not None and abs(held["end"] - origin - start) < NEAR:
                        held["end"] = origin + start + length
                    else:
                        held = dict(start=origin + start, end=origin + start + length, pitch=midi,
                                    name=(pitch.findtext("step"), alter), staff=staff, beat=start)
                        notes.append(held)
                    if "start" in ties:
                        open_ties[staff, midi] = held
                top = max(top, cursor)
            origin += top
    if not notes:
        raise ValueError(f"No notes in {path.name}")
    staves = {staff: i for i, staff in enumerate(sorted({n["staff"] for n in notes}), 1)}
    for n in notes:
        n["staff"] = staves[n["staff"]]
    return notes, symbols


def match(truth, notes, scale):
    """Pair equal pitches after the constant shift that most pairs agree on."""
    by_pitch = defaultdict(list)
    for n in truth:
        by_pitch[n["pitch"]].append(n)
    votes = Counter(round((n["start"] / scale - t["start"]) * 24)
                    for n in notes for t in by_pitch[n["pitch"]])
    if not votes:
        return []
    shift = max(votes, key=lambda v: (votes[v], -abs(v))) / 24
    pairs, used = [], set()
    for n in sorted(notes, key=lambda n: n["start"]):
        options = [t for t in by_pitch[n["pitch"]] if id(t) not in used
                   and abs(n["start"] / scale - shift - t["start"]) <= NEAR]
        if options:
            best = min(options, key=lambda t: (t["staff"] != n["staff"],
                                               abs(t["end"] - t["start"]
                                                   - (n["end"] - n["start"]) / scale)))
            used.add(id(best))
            pairs.append((best, n))
    return pairs


def exact_metrics(truth, notes, fields):
    """Count each occurrence once, ignoring only floating-point noise."""
    def counts(rows):
        return Counter(tuple(round(n[k], 7) if isinstance(n[k], float) else n[k]
                             for k in fields) for n in rows)

    hits = sum((counts(truth) & counts(notes)).values())
    return dict(precision=hits / len(notes), recall=hits / len(truth),
                f1=2 * hits / (len(notes) + len(truth)))


def strict_scores(truth, notes):
    """Compare written positions, including leading rests, without tempo scaling."""
    attacks = ("start", "pitch")
    durations = (*attacks, "end")
    return dict(attacks=exact_metrics(truth, notes, attacks),
                durations=exact_metrics(truth, notes, durations),
                written=exact_metrics(truth, notes, (*durations, "staff", "name", "beat")))


def compare_scores(truth_path, path):
    truth, truth_symbols = read_score(truth_path)
    notes, symbols = read_score(path)
    # A score may be right apart from being written in halved or doubled values.
    scale, pairs = max(((s, match(truth, notes, s)) for s in (1, 2, .5)),
                       key=lambda item: len(item[1]))

    def agrees(test):
        return sum(map(test, *zip(*pairs))) if pairs else 0

    good = {"lengths": agrees(lambda t, n: abs((n["end"] - n["start"]) / scale
                                               - t["end"] + t["start"]) <= NEAR),
            "staff": agrees(lambda t, n: t["staff"] == n["staff"]),
            "spelling": agrees(lambda t, n: t["name"] == n["name"])}
    beats = agrees(lambda t, n: abs(n["beat"] / scale - t["beat"]) <= NEAR)
    count = len(pairs)
    # A wrong note is one replacement, not a deletion and an insertion.
    edits = max(len(truth), len(notes)) - count + sum(count - v for v in good.values())
    return {"strict": strict_scores(truth, notes), "file": path.name, "truth_notes": len(truth), "notes": len(notes), "matched": count,
            "note_values": scale,
            "attacks": {"precision": count / len(notes), "recall": count / len(truth),
                        "f1": 2 * count / (len(truth) + len(notes))},
            **{name: v / count if count else 0. for name, v in good.items()},
            "bar_position": beats / count if count else 0.,
            "edits_per_100": 100 * edits / len(truth),
            "written_symbols": symbols, "truth_symbols": truth_symbols}


def write_comparison(paths, truth, output):
    rows = [compare_scores(truth, path) for path in paths]
    folder = compare.new_folder(output, "scores-")
    lines = ["# Written score comparison", "", f"Correct score {truth.name}.", "",
             "| Score | Attacks F1 | Lengths | Staff | Spelling | Bar position "
             "| Edits per 100 notes | Notes and rests |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for row in rows:
        values = {1: "", 2: " (doubled note values)", .5: " (halved note values)"}
        lines.append(f"| {row['file'].replace('|', '&#124;')}{values[row['note_values']]} "
                     f"| {row['attacks']['f1']:.3f} | {row['lengths']:.0%} | {row['staff']:.0%} "
                     f"| {row['spelling']:.0%} | {row['bar_position']:.0%} "
                     f"| {row['edits_per_100']:.0f} "
                     f"| {row['written_symbols']} of {row['truth_symbols']} |")
    lines += ["", "## Strict comparison", "",
              "No time shift or tempo scaling. Each column adds requirements to the previous one.",
              "", "| Score | Pitch and onset F1 | With duration | With staff, spelling and beat |",
              "|---|---:|---:|---:|"]
    for row in rows:
        strict = row["strict"]
        lines.append(f"| {row['file'].replace('|', '&#124;')} | {strict['attacks']['f1']:.3f} "
                     f"| {strict['durations']['f1']:.3f} | {strict['written']['f1']:.3f} |")
    lines += ["", "## Reading the normalized comparison", "", "Lengths, staff, spelling and bar position are shares of the matched notes.",
              "Edits are estimated from wrong, missing and extra notes and those shares.",
              "They are not measured editing time. A bar added or lost midway counts against",
              "every later note."]
    (folder / "scores.json").write_text(json.dumps({"truth": truth.name, "scores": rows}, indent=2),
                                        encoding="utf-8")
    report = folder / "scores.md"
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report
