"""Estimate beats, meter, bar lines and key from performed notes, including drums."""

import numpy as np
from scipy.signal import find_peaks

from .beats import beat_at, follow, misfit, time_at

KEYS = {}
for mode, names in [("major", "Cb Gb Db Ab Eb Bb F C G D A E B F# C#"),
                    ("minor", "Ab Eb Bb F C G D A E B F# C# G# D# A#")]:
    KEYS.update({name + " " + mode: i for i, name in enumerate(names.split(), -7)})


def rank_keys(notes):
    """Every key as (fit, name), best first."""
    chroma = np.zeros(12)
    for n in notes:
        if not n["is_drum"]:
            chroma[round(n["pitch"]) % 12] += n["end_s"] - n["start_s"]
    profiles = {"major": [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88],
                "minor": [6.33, 2.68, 3.52, 5.38, 2.6, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]}
    if np.std(chroma) < 1e-9:
        return [(0., "C major")]
    def score(key):
        mode = key.split()[1]
        tonic = (KEYS[key] * 7 + (9 if mode == "minor" else 0)) % 12
        return np.corrcoef(chroma, np.roll(profiles[mode], tonic))[0, 1] - abs(KEYS[key]) * .002
    return sorted(((float(score(key)), key) for key in KEYS), reverse=True)


def rank_tempos(times, weights, window=None):
    """Up to five (BPM, strength) pairs, best first.

    A window in seconds sums shorter stretches, which survives a changing tempo.
    """
    # A fine spectral search keeps accumulated rounding drift small on long takes.
    impulse = np.bincount(np.rint((times - times.min()) * 100).astype(int), weights=weights)
    if window is None or len(impulse) <= window * 100:
        pieces = [impulse]
    else:
        width = int(window * 100)
        pieces = [impulse[a:a+width] * np.hanning(width)[:len(impulse[a:a+width])]
                  for a in range(0, len(impulse) - width // 2, width // 2)]
    size = 1 << max(16, (max(map(len, pieces)) * 8).bit_length())
    spectrum = sum(abs(np.fft.rfft(piece, size)) for piece in pieces)
    bpms = np.fft.rfftfreq(size, .01) * 60
    indices = np.flatnonzero((bpms >= 55) & (bpms <= 180))
    strength = (spectrum[indices] + .56 * spectrum[2*indices] + .25 * spectrum[4*indices])
    strength *= 1 - .18 * np.abs(np.log2(bpms[indices]/105))
    peaks = find_peaks(strength, distance=max(1, int(size/2000)))[0]
    return [(round(float(bpms[indices[i]]), 3), float(strength[i]))
            for i in sorted(peaks, key=lambda i: -strength[i])[:5]]


def salience(notes, period):
    """Long and low notes tend to mark beats and bar lines."""
    pitches = [n["pitch"] for n in notes if not n["is_drum"]]
    middle = np.median(pitches) if pitches else 60
    return np.array([(1.6 if n["is_drum"] else 1.) * (n["velocity"] / 80) * (
        .5 + min((n["end_s"] - n["start_s"]) / period, 4)
        + (0 if n["is_drum"] else max(0, middle - n["pitch"]) / 8)) for n in notes])


def beat_profile(positions, weight):
    """Salience of the notes on each beat, and the number of the first beat."""
    on = np.abs(positions - np.round(positions)) < .13
    beats = np.round(positions[on]).astype(int)
    first = int(np.floor(positions.min() + .13))
    profile = np.zeros(max(beats.max(initial=first), first) - first + 1)
    np.add.at(profile, beats - first, weight[on])
    return profile, first


def repeat_strength(profile, lag):
    """How well the profile repeats after ``lag`` beats, from -1 to 1."""
    if len(profile) < lag + 4 or np.std(profile) < 1e-9:
        return 0.
    centred = profile - profile.mean()
    return float(centred[lag:] @ centred[:-lag] / (len(centred) - lag) / centred.var())


def accent_grid(times, weights, meter):
    """Test a stable bar pulse against the subdivisions of all played notes."""
    typical = np.median(weights)
    if weights.max() < 1.25 * typical:
        return None
    # Collapse simultaneous chord attacks so dense chords do not get extra votes.
    loud = np.sort(times[weights >= max(1.25 * typical, .9 * weights.max())])
    accents = loud[np.r_[True, np.diff(loud) > .08]]
    if len(accents) < 6:
        return None
    bar, origin = np.polyfit(np.arange(len(accents)), accents, 1)
    residual = accents - (origin + bar * np.arange(len(accents)))
    if bar < 1 or bar > 4.5 or max(abs(residual)) > .08:
        return None
    candidates = []
    for quarters in (3, 4):
        if meter and quarters != {"4/4": 4, "3/4": 3, "6/8": 3}.get(meter):
            continue
        period = bar / quarters
        if not 55 <= 60 / period <= 180:
            continue
        positions = (times - origin) / period
        candidates.append((misfit(positions), quarters, positions))
    if not candidates:
        return None
    candidates.sort()
    error, quarters, positions = candidates[0]
    if error > .06 or (len(candidates) > 1 and candidates[1][0] - error < .01):
        return None
    # Distinguish compound duple from simple triple using a recurring second
    # accent halfway through the bar, excluding downbeats.
    compound = False
    if quarters == 3:
        mid = (np.abs(positions % 3 - 1.5) < .13) & (weights > typical * 1.1)
        compound = len(set(np.floor(positions[mid] / 3))) >= .7 * len(accents)
    return float(60 * quarters / bar), float(origin), meter or ("6/8" if compound else f"{quarters}/4")


def infer_grid(notes, qpm=None, phase=None, meter=None, key=None, pickup=None, tempo="auto",
               taps=None):
    """``pickup`` is in quarters. ``taps`` is (beat times, index of a downbeat or None)."""
    times = np.array([n["start_s"] for n in notes])
    weights = np.array([max(1, n["velocity"]) * (1.6 if n["is_drum"] else 1.)
                        for n in notes])
    ranked_tempos = rank_tempos(times, weights)
    rivals = [bpm for bpm, _ in ranked_tempos]
    bpm = qpm if qpm is not None else (rivals[0] if rivals and len(times) >= 4 else 120.)
    if not 10 <= bpm <= 400:
        raise ValueError("QPM must be between 10 and 400")
    if phase is not None and not np.isfinite(phase):
        raise ValueError("Invalid phase")
    accent = None
    if qpm is None and phase is None and pickup is None and not taps and tempo != "follow":
        accent = accent_grid(times, weights, meter)
        if accent:
            bpm, phase, meter = accent
            # An accent later in the performance may have earlier complete bars.
            span = (4 if meter == "4/4" else 3) * 60 / bpm
            phase -= max(0, int((phase - times.min() + .05) / span)) * span
    period = 60 / bpm
    start = phase
    if start is None:
        offsets = np.arange(100) / 100
        distance = (times[:, None] / period - offsets + .5) % 1 - .5
        fit = np.exp(-.5 * (distance / .08)**2)
        start = float(offsets[np.argmax((weights * salience(notes, period)) @ fit)] * period)
        if start > period * .9:
            start -= period
    beats, followed = np.array([start, start + period]), False
    if taps:
        beats, followed = np.asarray(taps[0]), True
    elif not accent and tempo != "steady" and len(notes) >= 16:
        local = rank_tempos(times, weights, window=8.)
        guess = 60 / (qpm or (local[0][0] if local else bpm))
        weight = salience(notes, guess)
        path = follow(times, weight, guess)
        if path is not None:
            on, off = (sum(weight[np.abs((beat_at(times, path) + half + .5) % 1 - .5) < .1])
                       for half in (0, .5))
            if off > on:
                path = time_at(np.arange(-1, len(path)) + .5, path)
            # Every other beat clearly weaker at a fast tempo means that eighths were counted.
            counts, _ = beat_profile(beat_at(times, path), weight)
            pair = [counts[i::2].mean() for i in (0, 1)] if len(counts) > 8 else [1, 1]
            if 60 / np.median(np.diff(path)) > 140 and max(pair) > 1.5 * min(pair):
                lead = int(np.floor(beat_at(times.min(), path) + .13)) + int(np.argmax(pair))
                path = time_at(np.arange(lead % 2 - 2, len(path) + 2, 2), path)
            steady, loose = misfit(beat_at(times, beats)), misfit(beat_at(times, path))
            # One tempo reads better, so give it up only for a clear gain.
            if tempo == "follow" or (loose < .75 * steady and steady - loose > .01):
                beats, followed = path, True
    if followed:
        inside = beats[(beats >= times.min() - period) & (beats <= times.max() + period)]
        bpm = float(60 / np.mean(np.diff(inside if len(inside) > 1 else beats)))
        period = 60 / bpm
    positions = beat_at(times, beats)
    profile, first = beat_profile(positions, salience(notes, period))
    repeats = {"4/4": max(repeat_strength(profile, 4), repeat_strength(profile, 2)),
               "3/4": repeat_strength(profile, 3)}
    if meter is None:
        meter = "3/4" if repeats["3/4"] > repeats["4/4"] + .05 else "4/4"
        strong = lambda step: weights[np.abs(positions-step*np.round(positions/step)) < .1].sum()
        if meter == "3/4" and strong(1.5) > strong(1) * 1.15:
            meter = "6/8"
    bar = {"2/4": 2, "4/4": 4}.get(meter, 3)
    # Beat zero is the first bar line. Everything before it is the pickup.
    if phase is not None:
        zero = int(np.round(beat_at(phase, beats)))
    elif taps and taps[1] is not None:
        zero = taps[1]
        while zero - bar >= positions.min() - .13:
            zero -= bar
    elif pickup is not None:
        zero = int(np.round(positions.min() + pickup))
    else:
        classes = np.array([profile[i::bar].mean() if len(profile) > i else 0 for i in range(bar)])
        down = int(classes.argmax())
        if len(profile) < 2 * bar or classes[down] < 1.1 * max(classes[0], 1e-9):
            down = 0  # no clear evidence against starting on a bar line
        zero = first + down
    ranked = rank_keys(notes)
    # Keys that fit nearly as well, leaving out enharmonic twins of a better one.
    close, seen = [], set()
    for fit, name in ranked:
        sound = (KEYS[name] % 12, name.split()[1])
        if fit >= ranked[0][0] - .2 and sound not in seen:
            seen.add(sound)
            close.append(name)
    key = key or ranked[0][1]
    if key not in KEYS:
        raise ValueError("Use a key such as G major or D minor")
    # Renumber so that beat zero is the first bar line.
    index = np.arange(min(0, zero), max(len(beats), zero + 2)) if followed else np.array([zero, zero+1])
    return dict(accent_grid=bool(accent), flat_velocity=len({n["velocity"] for n in notes}) == 1,
                qpm=float(bpm), phase_s=float(time_at(zero, beats)), meter=meter, key=key,
                fifths=KEYS[key], tempo_followed=followed,
                beat_times=[float(t) for t in time_at(index, beats)],
                first_beat=int(index[0] - zero),
                tempo_candidates=rivals, key_candidates=close[:4],
                tempo_rival=(ranked_tempos[1][1] / ranked_tempos[0][1]
                             if len(ranked_tempos) > 1 else 0.),
                bar_repeats=repeats)
