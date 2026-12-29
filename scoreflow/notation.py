"""Turn performance events into measured notes. All positions are integer ticks."""

from collections import defaultdict
from fractions import Fraction
from itertools import accumulate
import math
import statistics

from .beats import beat_at, read_beats, time_at
from .hands import needs_two_staves, split_hands
from .rhythm import infer_grid

DIV = 24  # quarter note, supports 32nds and eighth-note triplets
MAX_VOICES = 4  # on one staff. MuseScore 4 refuses files with more


def assign_voices(events, reduce):
    """Keep chords together and place overlapping releases on independent lines.

    Returns how many notes had to end early because a staff ran out of voices.
    """
    shortened = set()

    def cut(chord, end):
        shortened.update(id(e) for e in chord)
        for e in chord:
            e["end"] = end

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
        while len(releases) > MAX_VOICES:
            # Join the two closest releases of this chord.
            ends = sorted(releases)
            end, late = min(zip(ends, ends[1:]), key=lambda pair: pair[1] - pair[0])
            cut(releases[late], end)
            releases[end] += releases.pop(late)
        sounding = sorted((line for line in active if line[0] > start), key=lambda line: line[0])
        for line in sounding[:max(0, len(sounding) + len(releases) - MAX_VOICES)]:
            # The line that would end first gives up its voice.
            cut(line[1], start)
            active[active.index(line)] = (start, line[1])
        for end, chord in sorted(releases.items(), key=lambda pair: -max(e["pitch"] for e in pair[1])):
            voice = next((i for i, (last, _) in enumerate(active) if last <= start), len(active))
            active[voice:voice+1] = [(end, chord)]
            for e in chord:
                e["voice"] = voice + 1
    return len(shortened)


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


def find_sixteenths(positions):
    """Beats with an attack that clearly sits between eighth notes."""
    return {math.floor(t / DIV) for t in positions
            if (t - round(t/6)*6)**2 < .5 * (t - round(t/12)*12)**2}


def quantize(notes, args):
    if not notes or not any(not n["is_drum"] for n in notes):
        raise ValueError("No pitched notes to score")
    for n in notes:
        if not (0 <= n["start_s"] < n["end_s"] < 86400 and 0 <= n["pitch"] <= 127
                and 1 <= n["velocity"] <= 127):
            raise ValueError("Invalid note in performance")
    try:
        lead = None if args.pickup_q is None else float(Fraction(args.pickup_q))
    except (ValueError, ZeroDivisionError) as exc:
        raise ValueError("Pickup must be a number of quarters such as 1 or 1/2") from exc
    rhythm = infer_grid(notes, args.qpm, args.phase_s, args.meter, args.key, lead, args.tempo,
                        read_beats(args.beats) if args.beats else None)
    numerator, denominator = map(int, rhythm["meter"].split("/"))
    bar = numerator * DIV * 4 // denominator
    pickup = Fraction(args.pickup_q or 0) * DIV
    if pickup.denominator != 1 or not 0 <= pickup < bar:
        raise ValueError("Pickup must fit inside one measure")
    pitched = [n for n in notes if not n["is_drum"]]
    period = 60 / rhythm["qpm"]
    def ticks(seconds):
        return float(beat_at(seconds, rhythm["beat_times"]) + rhythm["first_beat"]) * DIV
    def name(n):
        return "Piano" if args.layout == "piano" else f"{n['part'].title()} {n['track']+1}"
    members = defaultdict(list)
    for n in pitched:
        members[name(n)].append(n)
    hands = {}
    for group in members.values():
        if args.layout == "piano" or needs_two_staves(group):
            hands.update(zip(map(id, group), split_hands(group)))
    def place(n):
        return name(n), hands.get(id(n), 1)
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
    # An eighth grid suits most of the piece. Keep its occasional sixteenths too.
    sixteenths = defaultdict(set)
    if args.grid == "auto" and step == 12:
        attacks = defaultdict(list)
        for n in pitched:
            t = ticks(n["start_s"])
            if not in_triplet(t, place(n)):
                attacks[place(n)].append(t)
        sixteenths.update({staff: find_sixteenths(p) for staff, p in attacks.items()})
    if bar % step or pickup % step:
        raise ValueError("Grid must divide the bar and pickup")
    def unit(tick, staff):
        if in_triplet(tick, staff):
            return 8
        return 6 if math.floor(tick / DIV) in sixteenths[staff] else step
    def snap(seconds, staff):
        tick = ticks(seconds)
        size = unit(tick, staff)
        return round(tick/size)*size
    first = min(snap(n["start_s"], place(n)) for n in pitched)
    if first < 0 and args.pickup_q is None:
        pickup = min(bar-1, -first)
        if first % 3 or everywhere:  # a triplet position
            pickup = min(bar-DIV, math.ceil(-first / DIV) * DIV)
    if first < -pickup:
        raise ValueError("An attack precedes the pickup. Check phase and pickup length")
    rhythm.update(grid_q=step/DIV, pickup_q=int(pickup)/DIV, bar_ticks=bar,
                  triplet_beats=len(set().union(*triplets.values())),
                  sixteenth_beats=len(set().union(*sixteenths.values())))
    parts = {}
    moved = 0
    starts = {(place(n), snap(n["start_s"], place(n))) for n in pitched}
    unique = {}
    for n in sorted(pitched, key=lambda n: n["start_s"]):
        pitch = round(n["pitch"])
        part, staff = where = place(n)
        start = snap(n["start_s"], where)
        moved += abs(ticks(n["start_s"]) - start) * period / DIV > .05
        end, release = snap(n["end_s"], where), ticks(n["end_s"])
        joined = (where, end) in starts and abs(release - end) <= 1.5
        if math.floor(end / DIV) in sixteenths[where] and not joined:
            # Avoid a tiny rest after a note that was merely released early.
            end = round(release / step) * step
        end = max(start + unit(start, where), end) + int(pickup)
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
    shortened = sum(assign_voices(events, args.reduce)
                    for staves in parts.values() for events in staves.values())
    events = list(unique.values())
    count = math.ceil((max(e["end"] for e in events)-pickup) / bar)
    lengths = ([int(pickup)] if pickup else []) + [bar]*count
    if len(lengths) > 5000:
        raise ValueError("Too many bars. Check time units")
    # The written tempo changes at bar lines, so the score lasts as long as the performance.
    edges = [edge - int(pickup) for edge in accumulate(lengths, initial=0)]
    clock = [float(time_at(edge / DIV - rhythm["first_beat"], rhythm["beat_times"])) for edge in edges]
    rhythm.update(score_start_s=clock[0], bar_qpm=[
        60 * length / DIV / (b - a) if rhythm["tempo_followed"] else rhythm["qpm"]
        for length, a, b in zip(lengths, clock, clock[1:])])
    rhythm.update(bars=len(lengths), pitched_inputs=len(pitched),
                  merged_unisons=len(pitched)-len(events), reduced=args.reduce, moved_attacks=int(moved),
                  shortened_notes=shortened,
                  drums_excluded=len(notes)-len(pitched))
    return parts, lengths, rhythm
