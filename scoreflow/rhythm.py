"""Estimate a constant quarter-note grid from performed attacks, including drums."""

import numpy as np
from scipy.signal import find_peaks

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


def infer_grid(notes, qpm=None, phase=None, meter=None, key=None):
    times = np.array([n["start_s"] for n in notes])
    weights = np.array([max(1, n["velocity"]) * (1.6 if n["is_drum"] else 1.)
                        for n in notes])
    # A fine spectral search keeps accumulated rounding drift small on long takes.
    ticks = np.rint(times * 100).astype(int)
    impulse = np.bincount(ticks, weights=weights)
    size = 1 << max(16, (len(impulse) * 8).bit_length())
    spectrum = abs(np.fft.rfft(impulse, size))
    bpms = np.fft.rfftfreq(size, .01) * 60
    indices = np.flatnonzero((bpms >= 55) & (bpms <= 180))
    strength = (spectrum[indices] + .56 * spectrum[2*indices] + .25 * spectrum[4*indices])
    strength *= 1 - .18 * np.abs(np.log2(bpms[indices]/105))
    peaks = find_peaks(strength, distance=max(1, int(size/2000)))[0]
    choices = sorted(peaks, key=lambda i: -strength[i])[:5]
    rivals = [round(float(bpms[indices[i]]), 3) for i in choices]
    bpm = qpm if qpm is not None else (rivals[0] if rivals and len(times) >= 4 else 120.)
    if not 10 <= bpm <= 400:
        raise ValueError("QPM must be between 10 and 400")
    period = 60 / bpm
    if phase is None:
        offsets = np.arange(100) / 100
        distance = (times[:, None] / period - offsets + .5) % 1 - .5
        fit = np.exp(-.5 * (distance / .08)**2)
        phase = float(offsets[np.argmax(weights @ fit)] * period)
        if phase > period * .9:
            phase -= period
    if not np.isfinite(phase):
        raise ValueError("Invalid phase")
    beats = (times - phase) / period
    accents = {}
    for name, span in [("4/4", 4), ("3/4", 3), ("6/8", 3)]:
        distance = (beats[:, None] - np.arange(span) + span / 2) % span - span / 2
        pattern = weights @ np.exp(-.5 * (distance / .1)**2)
        contrast = (pattern.max() - pattern.mean()) / max(1, pattern.sum())
        accents[name] = float(contrast)
    if meter is None:
        meter = "3/4" if accents["3/4"] > accents["4/4"] + .09 else "4/4"
        strong = lambda step: weights[np.abs(beats-step*np.round(beats/step)) < .1].sum()
        if meter == "3/4" and strong(1.5) > strong(1) * 1.15:
            meter = "6/8"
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
    return dict(qpm=bpm, phase_s=phase, meter=meter, key=key, fifths=KEYS[key],
                tempo_candidates=rivals, key_candidates=close[:4],
                tempo_rival=float(strength[choices[1]] / strength[choices[0]]) if len(choices) > 1 else 0.,
                accent_contrast=accents)
