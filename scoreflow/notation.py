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


def find_triplets(positions):
    """Beats whose attacks clearly fit eighth-note triplets better than sixteenths."""
    beats = defaultdict(list)
    for tick in positions:
        beats[math.floor(tick / DIV)].append(tick % DIV)
    found, partial = set(), set()
    for beat, offsets in beats.items():
        def error(step):
            return sum((x - round(x/step)*step)**2 for x in offsets)
        inner = {round(x/8)*8 for x in offsets} & {8, 16}
        if inner and error(8) < .5 * error(6):
            (found if len(inner) == 2 else partial).add(beat)
    # One inner attack alone could be a loose sixteenth. Trust it beside a full triplet.
    queue = list(found)
    while queue:
        beat = queue.pop()
        for near in {beat-1, beat+1} & partial - found:
            found.add(near)
            queue.append(near)
    return found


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
    def place(n):
        if args.layout == "piano":
            return "Piano", 2 if round(n["pitch"]) < 60 else 1
        return f"{n['part'].title()} {n['track']+1}", 1
    everywhere = args.grid == "1/3"
    if everywhere and rhythm["meter"] == "6/8":
        raise ValueError("The triplet grid needs a quarter-note beat, not 6/8")
    if everywhere and pickup % DIV:
        raise ValueError("The triplet grid needs a pickup in whole quarters")
    triplets = defaultdict(set)
    if args.grid == "auto" and rhythm["meter"] != "6/8":
        attacks = defaultdict(list)
        for n in pitched:
            attacks[place(n)].append(ticks(n["start_s"]))
        # A triplet pickup is written as a whole beat and must fit before the bar.
        earliest = 0 if pickup % DIV else 1 - bar//DIV
        triplets.update({staff: {b for b in find_triplets(positions) if b >= earliest}
                         for staff, positions in attacks.items()})
    def in_triplet(tick, staff):
        return everywhere or math.floor(tick / DIV) in triplets[staff]
    if args.grid == "auto":
        # Prefer eighths when at least 90% of attacks outside triplets already fit.
        plain = [t for n in pitched for t in [ticks(n["start_s"])] if not in_triplet(t, place(n))]
        step = next((s for s in (12, 6) if sum(abs(t - round(t/s)*s)*period/DIV <= .05
                    for t in plain) >= .9 * len(plain)), 6)
    else:
        step = int(Fraction(args.grid) * DIV)
    if bar % step or pickup % step:
        raise ValueError("Grid must divide the bar and pickup")
    def unit(tick, staff):
        return 8 if in_triplet(tick, staff) else step
    def snap(seconds, staff):
        tick = ticks(seconds)
        size = unit(tick, staff)
        return round(tick/size)*size
    first = min(snap(n["start_s"], place(n)) for n in pitched)
    if first < 0 and args.pickup_q is None:
        pickup = min(bar-step, -first)
        if first % step or everywhere:
            pickup = min(bar-DIV, math.ceil(-first / DIV) * DIV)
    if first < -pickup:
        raise ValueError("An attack precedes the pickup. Check phase and pickup length")
    rhythm.update(grid_q=step/DIV, pickup_q=int(pickup)/DIV, bar_ticks=bar,
                  triplet_beats=len(set().union(*triplets.values())))
    parts = {}
    unique = {}
    for n in sorted(pitched, key=lambda n: n["start_s"]):
        pitch = round(n["pitch"])
        part, staff = where = place(n)
        start = snap(n["start_s"], where)
        end = max(start + unit(start, where), snap(n["end_s"], where)) + int(pickup)
        start += int(pickup)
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
