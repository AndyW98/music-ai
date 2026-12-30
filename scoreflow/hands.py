"""Split keyboard notes between two hands with a dividing pitch that moves with the music."""

import numpy as np

SPLITS = np.arange(36, 85)  # notes below the split belong to the left hand


def needs_two_staves(notes):
    """Whether a part often plays both well below the treble staff and well above the bass."""
    pitches = np.array([n["pitch"] for n in notes])
    fewest = min(np.sum(pitches <= 52), np.sum(pitches >= 64))
    return bool(fewest >= max(4, .1 * len(pitches)))


def split_hands(notes):
    """Return a staff (1 right, 2 left) for every note."""
    order = sorted(range(len(notes)), key=lambda i: notes[i]["start_s"])
    groups = []
    for i in order:
        if groups and notes[i]["start_s"] - notes[groups[-1][0]]["start_s"] <= .04:
            groups[-1].append(i)
        else:
            groups.append([i])
    move = .25 * np.abs(SPLITS[:, None] - SPLITS[None, :])
    total, choices, held = np.zeros(len(SPLITS)), [], []
    for group in groups:
        start = notes[group[0]]["start_s"]
        held = [i for i in held if notes[i]["end_s"] > start + .03]
        pitches = np.array([notes[i]["pitch"] for i in [*group, *held]])
        held += group
        below = pitches[None, :] < SPLITS[:, None]
        # Distance from the split to the nearest note on each side.
        gap = np.where(below, SPLITS[:, None] - .5 - pitches, pitches - SPLITS[:, None] + .5)
        cost = np.maximum(0, 5 - gap.min(axis=1)) + .06 * np.abs(SPLITS - 60)
        for side in (below, ~below):
            top = np.where(side, pitches, -np.inf).max(axis=1)
            low = np.where(side, pitches, np.inf).min(axis=1)
            span = np.where(side.any(axis=1), top - low, 0)
            cost += 1.5 * np.maximum(0, span - 12)
        # Prefer to use both hands for a chord.
        if pitches.max() - pitches.min() > 7:
            cost += 2 * (below.all(axis=1) | (~below).all(axis=1))
        step = move + total[None, :]
        choices.append(step.argmin(axis=1))
        total = step.min(axis=1) + cost
    staves = [1] * len(notes)
    k = int(total.argmin())
    for group, choice in zip(reversed(groups), reversed(choices)):
        for i in group:
            staves[i] = 2 if notes[i]["pitch"] < SPLITS[k] else 1
        k = choice[k]
    return staves
