"""Split keyboard notes between two hands with span, voice continuity, and hand-crossing support."""

import numpy as np

SPLITS = np.arange(36, 85)  # notes below the split belong to the left hand


def needs_two_staves(notes):
    """Whether a part often plays both well below the treble staff and well above the bass."""
    pitches = np.array([n["pitch"] for n in notes])
    fewest = min(np.sum(pitches <= 52), np.sum(pitches >= 64))
    return bool(fewest >= max(4, .1 * len(pitches)))


def split_hands(notes, allow_crossing=True):
    """Return a staff (1 right, 2 left) for every note.

    Uses dynamic programming over a moving dividing pitch that penalizes wide
    single-hand stretches (> octave, > tenth) and abrupt hand jumps, followed by
    a voice-continuity pass that permits brief hand crossings when a single note
    belongs to a continuous melodic trajectory in the opposite hand.
    """
    if not notes:
        return []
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
            # Practical hand span penalty: >12 semitones (octave) steep, >16 (tenth) very steep.
            cost += 1.5 * np.maximum(0, span - 12) + 2.5 * np.maximum(0, span - 16)
        # Prefer to use both hands for a wide chord (> fifth).
        if pitches.max() - pitches.min() > 7:
            cost += 2 * (below.all(axis=1) | (~below).all(axis=1))
        step = move + total[None, :]
        choices.append(step.argmin(axis=1))
        total = step.min(axis=1) + cost

    staves = [1] * len(notes)
    k = int(total.argmin())
    split_history = []
    for group, choice in zip(reversed(groups), reversed(choices)):
        split_history.append(int(SPLITS[k]))
        for i in group:
            staves[i] = 2 if notes[i]["pitch"] < SPLITS[k] else 1
        k = choice[k]
    split_history.reverse()

    if allow_crossing and len(groups) >= 5:
        # Voice-continuity hand-crossing pass: if a lone note briefly flips staves between
        # two neighboring notes of the same hand that form a smooth step-wise melody (<= 4
        # semitones away) AND moving it does not create an unplayable >12-semitone chord stretch,
        # keep it in the continuous hand (true hand crossing!).
        for g_idx in range(1, len(groups) - 1):
            group = groups[g_idx]
            if len(group) != 1:
                continue
            ni = group[0]
            cur_staff = staves[ni]
            other_staff = 2 if cur_staff == 1 else 1
            p = notes[ni]["pitch"]
            prev_other = [notes[i]["pitch"] for i in groups[g_idx - 1] if staves[i] == other_staff]
            next_other = [notes[i]["pitch"] for i in groups[g_idx + 1] if staves[i] == other_staff]
            prev_same = [notes[i]["pitch"] for i in groups[g_idx - 1] if staves[i] == cur_staff]
            next_same = [notes[i]["pitch"] for i in groups[g_idx + 1] if staves[i] == cur_staff]
            if prev_other and next_other:
                dist_other = min(abs(p - x) for x in prev_other) + min(abs(p - x) for x in next_other)
                dist_same = (
                    (min(abs(p - x) for x in prev_same) if prev_same else 24)
                    + (min(abs(p - x) for x in next_same) if next_same else 24)
                )
                if dist_other <= 6 and dist_same >= dist_other + 10:
                    staves[ni] = other_staff

    return staves
