"""Turn performance events into measured notes. All positions are integer ticks."""

from collections import defaultdict
from fractions import Fraction
import math
import statistics

from .rhythm import infer_grid

DIV = 24  # quarter note, supports 32nds and eighth-note triplets


def assign_voices(events, reduce):
    """Keep chords together and place overlapping releases on independent lines."""
    by_start = defaultdict(list)
    for event in events:
        by_start[event["start"]].append(event)
    active = []
    for start, group in sorted(by_start.items()):
        if reduce:
            # A keyboard reduction articulates a single chord per hand.
            if active and active[0][0] > start:
                for previous in active[0][1]:
                    previous["end"] = start
            end = int(statistics.median_high([e["end"] for e in group]))
            for e in group:
                e.update(end=end, voice=1)
            active = [(end, group)]
            continue
        releases = defaultdict(list)
        for e in group:
            releases[e["end"]].append(e)
        for end, chord in sorted(releases.items(), key=lambda pair: -max(e["pitch"] for e in pair[1])):
            voice = next((i for i, (last, _) in enumerate(active) if last <= start), len(active))
            active[voice:voice+1] = [(end, chord)]
            for e in chord:
                e["voice"] = voice + 1


def quantize(notes, args):
    if not notes or not any(not n["is_drum"] for n in notes):
        raise ValueError("No pitched notes to score")
    for n in notes:
        if not (0 <= n["start_s"] < n["end_s"] < 86400 and 0 <= n["pitch"] <= 127
                and 1 <= n["velocity"] <= 127):
            raise ValueError("Invalid note in performance")
    rhythm = infer_grid(notes, args.qpm, args.phase_s, args.meter, args.key)
    numerator, denominator = map(int, rhythm["meter"].split("/"))
    bar = numerator * DIV * 4 // denominator
    try:
        pickup = Fraction(args.pickup_q or 0) * DIV
    except (ValueError, ZeroDivisionError) as exc:
        raise ValueError("Pickup must be a number of quarters such as 1 or 1/2") from exc
    if pickup.denominator != 1 or not 0 <= pickup < bar:
        raise ValueError("Pickup must fit inside one measure")
    pitched = [n for n in notes if not n["is_drum"]]
    period = 60 / rhythm["qpm"]
    def ticks(seconds):
        return (seconds - rhythm["phase_s"]) * DIV / period
    if args.grid == "auto":
        # Prefer eighths when at least 90% of attacks already fit.
        step = next((s for s in (12, 6) if sum(abs(ticks(n["start_s"]) -
                    round(ticks(n["start_s"])/s)*s)*period/DIV <= .05
                    for n in pitched) >= .9 * len(pitched)), 6)
    else:
        step = int(Fraction(args.grid) * DIV)
    if step == 8 and rhythm["meter"] == "6/8":
        raise ValueError("The triplet grid needs a quarter-note beat, not 6/8")
    if bar % step or pickup % step:
        raise ValueError("Grid must divide the bar and pickup")
    first = min(round(ticks(n["start_s"])/step)*step for n in pitched)
    if first < 0 and args.pickup_q is None:
        pickup = min(bar-step, -first)
    if first < -pickup:
        raise ValueError("An attack precedes the pickup. Check phase and pickup length")
    rhythm.update(grid_q=step/DIV, pickup_q=int(pickup)/DIV, bar_ticks=bar)
    parts = {}
    unique = {}
    for n in sorted(pitched, key=lambda n: n["start_s"]):
        pitch = round(n["pitch"])
        start = round(ticks(n["start_s"])/step)*step + int(pickup)
        end = max(start+step, round(ticks(n["end_s"])/step)*step + int(pickup))
        if args.layout == "piano":
            part, staff = "Piano", 2 if pitch < 60 else 1
        else:
            part, staff = f"{n['part'].title()} {n['track']+1}", 1
        parts.setdefault(part, defaultdict(list))
        key = (part, staff, start, pitch)
        if key in unique:
            event = unique[key]
            event["ids"].append(n["id"])
            event["end"] = max(end, event["end"])
            continue
        event = dict(start=start, end=end, pitch=pitch, velocity=int(n["velocity"]),
                     ids=[n["id"]], staff=staff, part=part)
        parts[part][staff].append(event)
        unique[key] = event
    for staves in parts.values():
        for events in staves.values():
            assign_voices(events, args.reduce)
    events = list(unique.values())
    count = math.ceil((max(e["end"] for e in events)-pickup) / bar)
    lengths = ([int(pickup)] if pickup else []) + [bar]*count
    if len(lengths) > 5000:
        raise ValueError("Too many bars. Check time units")
    rhythm.update(bars=len(lengths), pitched_inputs=len(pitched),
                  merged_unisons=len(pitched)-len(events), reduced=args.reduce,
                  drums_excluded=len(notes)-len(pitched))
    return parts, lengths, rhythm
