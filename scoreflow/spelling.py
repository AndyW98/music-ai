"""Choose note names from the key, active chord harmony, local key, and melodic motion."""

from collections import Counter, defaultdict

from .rhythm import KEYS

# Exact chord-tone offsets along the line of fifths relative to the chord root's fifths position.
# Example: major triad = (0 root, +4 major 3rd, +1 perfect 5th); minor triad = (0, -3 minor 3rd, +1).
CHORD_FIFTH_OFFSETS = {
    "major": {0: 0, 4: 4, 7: 1},
    "minor": {0: 0, 3: -3, 7: 1},
    "diminished": {0: 0, 3: -3, 6: -6},
    "augmented": {0: 0, 4: 4, 8: 8},
    "dominant": {0: 0, 4: 4, 7: 1, 10: -2},
    "major-seventh": {0: 0, 4: 4, 7: 1, 11: 5},
    "minor-seventh": {0: 0, 3: -3, 7: 1, 10: -2},
    "half-diminished": {0: 0, 3: -3, 6: -6, 10: -2},
    "diminished-seventh": {0: 0, 3: -3, 6: -6, 9: -9},
    "suspended-fourth": {0: 0, 5: -1, 7: 1},
    "suspended-second": {0: 0, 2: 2, 7: 1},
}


def _place_to_name(place: int, pitch: int):
    step = "FCGDAEB"[(place + 1) % 7]
    alter = (place + 1) // 7
    if abs(alter) > 2:
        return None
    return step, alter, (pitch - alter) // 12 - 1


def _spell_in_chord(pitch: int, chord: dict, key: str):
    """Spell a chord tone consistently with its root and quality on the line of fifths."""
    offsets = CHORD_FIFTH_OFFSETS.get(chord.get("quality", ""))
    if not offsets:
        return None
    root_pc = int(chord["root_pc"]) % 12
    iv = (round(pitch) - root_pc) % 12
    if iv not in offsets:
        return None
    # Place the chord root closest to the current key's fifths center (C = 0).
    fifths = KEYS[key]
    lowest = fifths - 4
    root_place = lowest + (root_pc * 7 - lowest) % 12
    # Keep root within reasonable spelling range (no double-altered chord roots).
    if abs((root_place + 1) // 7) > 1:
        return None
    tone_place = root_place + offsets[iv]
    # Avoid unnecessary double sharps/flats when spelling common chords.
    if abs((tone_place + 1) // 7) > 1:
        return None
    return _place_to_name(tone_place, round(pitch))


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


def _is_diatonic(pitch: int, key: str) -> bool:
    fifths, minor = KEYS[key], key.endswith("minor")
    tonic = ((fifths * 7 + (9 if minor else 0)) % 12)
    scale = (0, 2, 3, 5, 7, 8, 10) if minor else (0, 2, 4, 5, 7, 9, 11)
    return ((round(pitch) - tonic) % 12) in scale


_WHITE_KEY_ENHARMONICS = {("E", 1), ("B", 1), ("C", -1), ("F", -1)}


def spell_events(events, key, chords=None, local_keys=None):
    """Name every event once, using key, optional local modulations, active chords and voice motion."""
    def key_at(tick):
        if local_keys:
            for reg in local_keys:
                if reg["start_tick"] <= tick < reg["end_tick"]:
                    return reg["key"]
        return key

    def chord_at(tick):
        if chords:
            for ch in chords:
                if ch["start_tick"] <= tick < ch["end_tick"]:
                    return ch
        return None

    voices = defaultdict(lambda: defaultdict(list))
    for e in events:
        voices[e["voice"]][e["start"]].append(e)
    for groups in voices.values():
        ordered = [group for _, group in sorted(groups.items())]
        for group, after in zip(ordered, [*ordered[1:], []]):
            following = {e["pitch"] for e in after}
            for e in group:
                active_key = key_at(e["start"])
                chord = chord_at(e["start"])
                chosen = None
                # Use chord-aware spelling when the chord has solid harmonic support (at least 2
                # chord tones, or 3 when overriding a note already diatonic in active_key).
                tone_count = chord.get("chord_tone_count", 3) if chord else 0
                if chord and chord.get("confidence", 0.0) >= 0.55 and tone_count >= 2:
                    cand = _spell_in_chord(e["pitch"], chord, active_key)
                    if cand is not None:
                        diatonic = _is_diatonic(e["pitch"], active_key)
                        exotic = (cand[0], cand[1]) in _WHITE_KEY_ENHARMONICS and abs(KEYS[active_key]) <= 4
                        if exotic and tone_count < 3:
                            cand = None
                        elif diatonic and (tone_count < 3 or exotic or chord.get("confidence", 0.0) < 0.70):
                            cand = None
                    if cand is not None and cand[1] != 0:
                        _, alter, _ = cand
                        if alter > 0 and (e["pitch"] - 1 in following) and (e["pitch"] + 1 not in following):
                            cand = None
                        elif alter < 0 and (e["pitch"] + 1 in following) and (e["pitch"] - 1 not in following):
                            cand = None
                    chosen = cand
                e["name"] = chosen or spell(e["pitch"], active_key, following)

    # Repeated-motif spelling consistency: if identical 4-note pitch sequences recur in the same
    # voice with identical local key, unify them to the majority spelling.
    for groups in voices.values():
        line = [max(group, key=lambda ev: ev["pitch"]) for _, group in sorted(groups.items())]
        if len(line) < 8:
            continue
        motif_votes = defaultdict(Counter)
        motif_spans = defaultdict(list)
        for i in range(len(line) - 3):
            win = line[i:i + 4]
            sig = (tuple(n["pitch"] for n in win), key_at(win[0]["start"]))
            if len(set(sig[0])) >= 3:
                names = tuple(n["name"] for n in win)
                motif_votes[sig][names] += 1
                motif_spans[sig].append(win)
        for sig, spans in motif_spans.items():
            if len(spans) >= 2 and len(motif_votes[sig]) > 1:
                best_names = motif_votes[sig].most_common(1)[0][0]
                for win in spans:
                    for ev, name in zip(win, best_names):
                        ev["name"] = name
