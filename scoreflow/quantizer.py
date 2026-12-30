"""Choose subdivisions across neighboring beats on one staff (24 ticks per quarter)."""

from collections import defaultdict
from statistics import median


def group_attacks(notes, ticks):
    """Align tightly spread chord tones, bounding the entire spread to avoid chaining."""
    positions = {}
    cluster = []
    pitches = set()

    def flush():
        center = median(ticks(n["start_s"]) for n in cluster)
        for n in cluster:
            positions[id(n)] = center

    for note in sorted(notes, key=lambda n: n["start_s"]):
        start = note["start_s"]
        pitch = round(note["pitch"])
        if cluster and (pitch in pitches or start - cluster[0]["start_s"] > .045
                        or ticks(start) - ticks(cluster[0]["start_s"]) > 2.4
                        or cluster[0]["end_s"] <= start):
            flush()
            cluster.clear()
            pitches.clear()
        cluster.append(note)
        pitches.add(pitch)
    flush()
    return positions


def subdivisions(notes, positions, triplets):
    """Minimize timing error plus complexity and grid changes via dynamic programming."""
    beats = defaultdict(list)
    for n in notes:
        t = positions[id(n)]
        beat = int(t // 24)
        if beat not in triplets:
            beats[beat].append((t, n))

    costs = {12: 0}
    parents = {}
    for beat, events in sorted(beats.items()):
        # Count a chord once. Allow 32nds only with evidence of a fast reattack.
        times = sorted({t for t, _ in events})
        last = {}
        repeats = []
        for t, n in sorted(events, key=lambda event: event[0]):
            key = n["track"], round(n["pitch"])
            if key in last:
                prev, earlier = last[key]
                if (t - prev >= 2 and n["start_s"] - earlier["start_s"] >= .045
                        and earlier["end_s"] <= n["start_s"] + .015):
                    repeats.append((prev, t))
            last[key] = t, n

        current = {}
        parents[beat] = {}
        for step in ([12, 6, 3] if repeats else [12, 6]):
            error = sum((t - round(t / step) * step)**2 for t in times)
            collisions = sum(round(a / step) == round(b / step) for a, b in repeats)
            # Squared tick costs. A finer grid must save roughly two ticks of
            # error. Separate clear reattacks even if rounding would merge them.
            penalty = {12: 0, 6: 5, 3: 16}[step]
            best, parent = min((cost + (2 if beat-1 in parents and old != step else 0), old)
                               for old, cost in costs.items())
            current[step] = best + error + penalty + 48 * collisions
            parents[beat][step] = parent
        costs = current
    choice = min(costs, key=costs.get)
    result = {}
    for beat in reversed(parents):
        result[beat] = choice
        choice = parents[beat][choice]
    return result
