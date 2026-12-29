"""Choose note names from the key and the direction each line moves."""

from collections import defaultdict

from .rhythm import KEYS


def spell(pitch, key, following=()):
    """Return (step, alter, octave). ``following`` holds the next pitches in the voice."""
    fifths, minor = KEYS[key], key.endswith("minor")
    # Positions on the line of fifths (C = 0, G = 1). The window covers the scale
    # plus common alterations, including raised sixths and sevenths in minor.
    lowest = fifths - (2 if minor else 3)
    place = lowest + (pitch * 7 - lowest) % 12
    degree = place - fifths
    if degree in ((7, 9, -2) if minor else (7, 8, -3)):
        if pitch + 1 in following and degree < 0:
            place += 12
        elif pitch - 1 in following and degree > 0:
            place -= 12
    step, alter = "FCGDAEB"[(place + 1) % 7], (place + 1) // 7
    if abs(alter) > 2:
        raise ValueError(f"Cannot spell MIDI pitch {pitch} in {key}")
    return step, alter, (pitch - alter) // 12 - 1


def spell_events(events, key):
    """Name every event once, so that tied fragments always agree."""
    voices = defaultdict(lambda: defaultdict(list))
    for e in events:
        voices[e["voice"]][e["start"]].append(e)
    for groups in voices.values():
        ordered = [group for _, group in sorted(groups.items())]
        for group, after in zip(ordered, [*ordered[1:], []]):
            following = {e["pitch"] for e in after}
            for e in group:
                e["name"] = spell(e["pitch"], key, following)
