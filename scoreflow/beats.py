"""Follow the beat through tempo changes. Positions count quarters from the first beat."""

import csv

import numpy as np

HOP = .005  # seconds


def beat_at(seconds, beats):
    """Position of a time. The first and last tempo continue beyond the ends."""
    beats = np.asarray(beats)
    i = np.clip(np.searchsorted(beats, seconds, side="right") - 1, 0, len(beats) - 2)
    return i + (seconds - beats[i]) / (beats[i+1] - beats[i])


def time_at(position, beats):
    beats = np.asarray(beats)
    i = np.clip(np.floor(position).astype(int), 0, len(beats) - 2)
    return beats[i] + (position - i) * (beats[i+1] - beats[i])


def read_beats(path):
    """Tapped quarter-note beats, and the index of the first marked downbeat."""
    with path.open(newline="", encoding="utf-8-sig") as stream:
        rows = list(csv.DictReader(stream))
    try:
        times = [float(row["time_s"]) for row in rows]
        down = [int(row.get("downbeat") or 0) for row in rows]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{path.name} needs a time_s column in seconds, and optionally downbeat "
                         "as 0 or 1") from exc
    if len(times) < 2 or not np.isfinite(times).all() or min(np.diff(times)) < .1:
        raise ValueError(f"{path.name} needs at least two rising times 0.1 s or more apart")
    return times, (down.index(1) if 1 in down else None)


def misfit(positions):
    """Typical distance from a quarter of a beat, in beats. Random timing gives 0.072."""
    return float(np.sqrt(np.mean((positions - np.round(positions * 4) / 4) ** 2)))


def follow(times, weights, period):
    """Beat times near ``period`` that may speed up or slow down gradually."""
    begin = times.min() - 2 * period
    size = int((times.max() - begin + 2 * period) / HOP) + 1
    onsets = np.zeros(size)
    np.add.at(onsets, np.rint((times - begin) / HOP).astype(int), np.sqrt(weights))
    kernel = np.exp(-.5 * (np.arange(-12, 13) * HOP / .02) ** 2)
    onsets = np.convolve(onsets, kernel, "same")
    onsets = np.minimum(onsets / (np.percentile(onsets[onsets > .01], 75) or 1.), 1.5)
    # State: a beat at this frame, reached by one of these beat lengths.
    lengths = np.unique(np.rint(period / HOP * np.exp(np.linspace(-.35, .35, 45))).astype(int))
    steps = np.log(lengths)[:, None] - np.log(lengths)[None, :]
    change = 150 * steps ** 2  # cost of changing tempo between two beats
    count = len(lengths)
    best = np.full((size, count), -np.inf)
    origin = np.full((size, count), -1)
    earliest = int((times.min() - begin) / HOP) + 2
    for t in range(size):
        value = onsets[t] - .35
        if t <= earliest:
            best[t] = value
        back = t - lengths
        valid = np.flatnonzero(back >= 0)
        if len(valid):
            # A beat often has an attack halfway through.
            half = .3 * onsets[t - lengths[valid] // 2]
            options = best[back[valid]] - change[valid]
            pick = options.argmax(axis=1)
            total = options[np.arange(len(valid)), pick] + value + half
            better = total > best[t, valid]
            best[t, valid[better]] = total[better]
            origin[t, valid[better]] = pick[better]
    tail = max(0, size - int(3 * period / HOP))
    t, k = np.unravel_index(best[tail:].argmax(), (size - tail, count))
    t += tail
    path = [t]
    while origin[t, k] >= 0:
        t, k = t - lengths[k], origin[t, k]
        path.append(t)
    beats = begin + np.array(path[::-1]) * HOP
    if len(beats) < 4:
        return None
    # Settle each beat on the average of nearby attacks.
    index = np.arange(len(beats))
    for _ in range(3):
        where = beat_at(times, beats)
        off = where - np.round(where * 4) / 4
        near = np.exp(-.5 * ((index[:, None] - where) / .8) ** 2) * weights * (abs(off) < .1)
        shift = (near @ off) / (near.sum(axis=1) + 1e-9 + .05 * near.sum(axis=1).max())
        beats = beats + shift * np.gradient(beats)
    return beats if min(np.diff(beats)) > .05 else None
