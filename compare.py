"""Compare a solo recording with a notation render.

Pipeline, for each of the two audio files (WAV, FLAC, OGG and other formats
that libsndfile reads):

1. ``read_audio`` loads the file and scales it to floating point full scale.
2. ``track`` estimates pitch every 10 ms with a YIN-style difference function.
3. ``segment`` groups consecutive pitched frames into notes.
4. ``analyze`` wraps steps 1-3 and caches the result by file content and range.

The two note lists are then paired by ``align`` (an edit-distance alignment
that tolerates missing and extra notes), measured by ``compare`` and scored
with mir_eval's note-matching metrics. ``main`` writes ``comparison.json``,
a short ``comparison.md``, level-matched listening copies and, on request, a
MIDI file of the reference notes.

Two subcommands help around that loop:

- ``compare.py check RENDER EVENTS`` scores the detector on a render whose
  written notes are known.
- ``compare.py render SCORE.musicxml`` synthesizes a MusicXML score to WAV
  without Dorico, so a draft can be tuned against the recording before the
  Dorico export is made.

Input files are only ever opened for reading. Every output is a new file.
"""

import argparse
import csv
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import xml.etree.ElementTree as ET

import mir_eval
import numpy as np
import pretty_midi
import pyloudnorm
from scipy import signal, stats
import soundfile

# Bump when ``read_audio``, ``track``, ``segment`` or the cached data changes,
# so that stale cache entries are never reused.
CACHE_VERSION = "v3"

# mir_eval note matching: onsets within 50 ms and pitch within 50 cents count
# as the same note. The offset score also needs the note end within 20% of the
# reference duration (or 50 ms, whichever is larger).
ONSET_TOLERANCE_S = .05
PITCH_TOLERANCE_CENTS = 50.
OFFSET_RATIO = .2

# General MIDI program for --midi (0-based; 73 is "Flute").
DEFAULT_MIDI_PROGRAM = 73

# A matched note is flagged for review below this tracker confidence.
REVIEW_CONFIDENCE = .85

# Event maps (--event-map): a detected render note is the written event when
# its attack is within 100 ms and its pitch within 50 cents. The detector check
# calls a matched note a boundary error when its attack is more than 30 ms, or
# its end more than 100 ms, from the written event.
MAP_ONSET_TOLERANCE_S = .1
MAP_PITCH_TOLERANCE_CENTS = 50.
BOUNDARY_ONSET_MS = 30.
BOUNDARY_OFFSET_MS = 100.

# Excerpts (--excerpts) run from the previous matched pair to the next one,
# plus this much padding on each side.
EXCERPT_PAD_S = .25


@dataclass
class Note:
    """One detected note event.

    Times are seconds from the start of the file (not the selected range).
    ``pitch`` is a fractional MIDI number relative to A440, so 69.25 is A4
    25 cents sharp. ``confidence`` is the median per-frame tracker confidence
    (0-1) and ``rms`` is the note's RMS level in full-scale units.
    ``start_reason`` says why the note begins (see ``segment``) and ``gaps``
    lists bridged unpitched gaps as ``[start_s, end_s]``.
    """

    start: float
    end: float
    pitch: float
    confidence: float
    rms: float
    start_reason: str = "first pitched frame"
    gaps: list = field(default_factory=list)


def read_audio(path):
    """Return ``(sample_rate, samples)`` with samples scaled to about -1..1.

    Uses soundfile (libsndfile), so WAV in any PCM or float format, FLAC and
    OGG Vorbis all work. Integer PCM is scaled by the magnitude of its most
    negative value (e.g. 32768 for 16-bit). Multichannel audio keeps its
    channel axis; ``analyze`` mixes it to mono later.
    """
    try:
        samples, rate = soundfile.read(path, dtype="float64")
    except soundfile.SoundFileError as error:
        # libsndfile errors are RuntimeErrors; report them like bad input.
        raise ValueError(f"Cannot read audio in {path}: {error}") from error
    if not samples.size or not np.all(np.isfinite(samples)):
        raise ValueError(f"Empty or invalid audio in {path}")
    return rate, samples


def track(mono, rate, start, stop):
    """Estimate pitch for each 10 ms hop of ``mono[start:stop]`` (seconds).

    Uses 40 ms analysis windows and searches roughly 120-2400 Hz. Returns
    ``(frames, hop_seconds)`` where each frame is
    ``[time_s, pitch_or_None, confidence, rms]``. Frames quieter than 0.8% of
    the clip's peak, or with confidence below 0.70, get ``None`` for pitch.
    """
    hop = round(rate * .01)
    width = round(rate * .04)
    # Lag range in samples: short lags = high pitch (2400 Hz), long = low (120 Hz).
    min_lag, max_lag = max(2, int(rate / 2400)), int(rate / 120)
    clip = mono[round(start * rate):round(stop * rate)]
    if len(clip) < width or not np.any(clip):
        raise ValueError("Selected range is silent or shorter than 40 ms")
    # Pad so each window is centred on its frame time.
    padded = np.pad(clip, width // 2)
    gate = np.max(np.abs(clip)) * .008
    frames = []
    for index in range(0, len(clip), hop):
        frame = padded[index:index + width]
        rms = float(np.sqrt(np.mean(frame**2)))
        pitch, confidence = None, 0.
        if rms >= gate:
            centered = frame - frame.mean()
            ac = signal.correlate(centered, centered, method="fft")[width - 1:]
            # YIN difference function d(lag) computed from the autocorrelation
            # and running energy, then the cumulative mean normalised form.
            power = np.r_[0, np.cumsum(centered**2)]
            lags = np.arange(1, max_lag + 2)
            difference = np.maximum(0, power[width - lags] + power[width] -
                                    power[lags] - 2 * ac[lags])
            curve = np.r_[1., difference * lags / np.maximum(np.cumsum(difference), 1e-15)]
            candidates = signal.find_peaks(-curve)[0]
            candidates = candidates[(candidates >= min_lag) & (candidates <= max_lag)]
            if len(candidates):
                # Prefer the first dip below the 0.15 threshold (avoids octave
                # errors); otherwise fall back to the deepest dip.
                good = candidates[curve[candidates] < .15]
                lag = good[0] if len(good) else candidates[np.argmin(curve[candidates])]
                confidence = float(np.clip(1 - curve[lag], 0, 1))
                if confidence >= .70:
                    # Parabolic interpolation for a sub-sample lag estimate.
                    left, center, right = curve[lag - 1:lag + 2]
                    delta = .5 * (left - right) / (left - 2 * center + right)
                    pitch = float(69 + 12 * np.log2(rate / (lag + delta) / 440))
        frames.append([start + index / rate, pitch, confidence, rms])
    return frames, hop / rate


# Segmentation (see ``segment``).
SPLIT_CENTS = 65.
MIN_NOTE_S = .055
MAX_BRIDGE_FRAMES = 3
REATTACK_DB = 6.
REATTACK_CONFIDENCE = .85


def reattacks(group):
    """Indices in ``group`` where a stable note is played again.

    A reattack is a local minimum of frame RMS that is at least 6 dB below
    the loudest frame of the previous 100 ms and at least 6 dB below the
    loudest of the next 50 ms, while the tone stays clearly pitched
    (confidence 0.85 or more). Breath and noise lower the confidence, and
    vibrato or a slow swell does not dip that far, so neither splits a note.
    Returns ``(index, dip_db, rise_db)`` tuples, at least 55 ms apart.
    """
    rms = np.array([f[3] for f in group])
    found, last = [], 0
    edge = int(np.ceil(MIN_NOTE_S / .01))
    for k in range(edge, len(group) - edge + 1):
        if group[k][1] is None or group[k][2] < REATTACK_CONFIDENCE or k - last < edge:
            continue
        if not (rms[k] <= rms[k - 1] and rms[k] <= rms[k + 1]) or rms[k] <= 0:
            continue
        dip = 20 * np.log10(rms[max(0, k - 10):k].max() / rms[k])
        rise = 20 * np.log10(rms[k + 1:k + 6].max() / rms[k])
        if dip >= REATTACK_DB and rise >= REATTACK_DB:
            found.append((k, float(dip), float(rise)))
            last = k
    return found


def segment(frames, hop, stop, candidates=None):
    """Group pitched frames into ``Note`` objects.

    A note ends at an unpitched frame or when the pitch moves more than 65
    cents from the median of the previous five frames, with two refinements
    that weigh pitch stability and attack evidence together:

    - A gap of up to three unpitched frames (30 ms) whose frames are audible
      but not periodic, such as a breath or a tracker dropout, is bridged when
      the pitch on both sides agrees within 65 cents. Silent frames (below
      the tracker's level gate) always end the note.
    - A stable note is split where ``reattacks`` finds a new attack, such as a
      slurred repeated note.

    Notes shorter than 55 ms are dropped; if ``candidates`` is a list, each
    dropped fragment is appended to it with the reason. ``stop`` closes any
    note still open at the range end.
    """
    def end_of(index):
        return frames[index + 1][0] if index + 1 < len(frames) else stop

    # Pass 1: runs of pitched frames, split at unpitched frames and pitch jumps.
    runs, current, reason = [], [], "first pitched frame"
    for index, frame in enumerate(frames):
        pitch = frame[1]
        if pitch is None:
            if current:
                runs.append((current, reason))
                current = []
            reason = "first pitched frame"
            continue
        if current:
            recent = np.median([frames[k][1] for k in current[-5:]])
            if abs(pitch - recent) * 100 > SPLIT_CENTS:
                runs.append((current, reason))
                current, reason = [], f"pitch change of {(pitch - recent) * 100:+.0f} cents"
        current.append(index)
    if current:
        runs.append((current, reason))

    # Pass 2: bridge short, audible unpitched gaps at the same pitch.
    merged = []
    for run, reason in runs:
        if merged:
            previous = merged[-1]
            gap = range(previous["frames"][-1] + 1, run[0])
            previous_pitches = [frames[k][1] for k in previous["frames"]
                                if frames[k][1] is not None][-5:]
            same = abs(np.median([frames[k][1] for k in run[:5]]) -
                       np.median(previous_pitches)) * 100 <= SPLIT_CENTS
            if 0 < len(gap) <= MAX_BRIDGE_FRAMES and same and all(frames[k][2] > 0 for k in gap):
                previous["frames"] += [*gap, *run]
                previous["gaps"].append([frames[gap[0]][0], frames[run[0]][0]])
                continue
        merged.append({"frames": list(run), "reason": reason, "gaps": []})

    # Pass 3: split at reattacks, then build notes.
    notes = []

    def close(indices, reason, gaps):
        pitched = [frames[k] for k in indices if frames[k][1] is not None]
        start, end = frames[indices[0]][0], end_of(indices[-1])
        values = np.asarray([f[1:] for f in pitched], dtype=float)
        pitch = float(np.median(values[:, 0]))
        if len(indices) * hop < MIN_NOTE_S - 1e-9:
            if candidates is not None:
                candidates.append({"start": start, "end": end, "pitch": pitch,
                                   "confidence": float(np.median(values[:, 1])),
                                   "reason": f"shorter than {MIN_NOTE_S * 1000:.0f} ms"})
            return
        notes.append(Note(start, end, pitch, float(np.median(values[:, 1])),
                          float(np.sqrt(np.mean(values[:, 2]**2))), reason,
                          [g for g in gaps if start <= g[0] < end]))

    for piece in merged:
        indices, reason = piece["frames"], piece["reason"]
        first = 0
        for k, dip, rise in reattacks([frames[i] for i in indices]):
            close(indices[first:k], reason, piece["gaps"])
            first, reason = k, f"reattack: level dipped {dip:.1f} dB and rose {rise:.1f} dB"
        close(indices[first:], reason, piece["gaps"])
    return notes


def analyze(path, start, end, cache):
    """Analyse ``path`` between ``start`` and ``end`` seconds, using the cache.

    The cache key is a SHA-256 of ``CACHE_VERSION``, the requested range
    and the file's bytes, so renaming a file still hits the cache while
    editing it or changing the range does not. Returns ``(data, cache_hit)``.
    ``end=None`` means the end of the file.
    """
    key = hashlib.sha256(f"{CACHE_VERSION}:{start}:{end}".encode())
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            key.update(block)
    target = cache / f"{key.hexdigest()}.json"
    if target.exists():
        try:
            return json.loads(target.read_text(encoding="utf-8")), True
        except json.JSONDecodeError:
            # An interrupted or concurrent writer may leave a partial cache entry.
            pass
    rate, samples = read_audio(path)
    stop = min(end, len(samples) / rate) if end is not None else len(samples) / rate
    if start >= stop:
        raise ValueError(f"Range starts outside {path.name}")
    # Peak and RMS are measured on the selected range across all channels;
    # pitch tracking uses a mono mix of the whole file, sliced by ``track``.
    clip = samples[round(start * rate):round(stop * rate)]
    mono = samples if samples.ndim == 1 else samples.mean(axis=1)
    frames, hop = track(mono, rate, start, stop)
    candidates = []
    notes = segment(frames, hop, stop, candidates)
    if not notes:
        raise ValueError(f"No stable solo notes detected in {path.name}")
    data = {"range": [start, stop], "peak": float(np.max(np.abs(clip))),
            "rms": float(np.sqrt(np.mean(clip**2))), "frames": frames,
            "notes": [asdict(note) for note in notes], "candidates": candidates}
    cache.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(data, allow_nan=False)
    try:
        # Exclusive create: never overwrite an entry another run just wrote.
        with target.open("x", encoding="utf-8") as out:
            out.write(encoded)
    except FileExistsError:
        pass
    return data, False


MAX_PAIR_DISTANCE_CENTS = 300.0


def align(original, render, allowed=None):
    """Global note alignment with insertions and deletions.

    Dynamic programming over the two note lists (like an edit distance).
    Pairing two notes costs up to 1.75 for pitch (free within 35 cents, then
    1 per 100 cents) plus up to 0.35 for a duration ratio. Skipping a note on
    either side costs 1. Notes more than three semitones apart are left
    unpaired, as are pairs for which ``allowed(i, j)`` is false. Returns
    ``(reference_index, render_index)`` pairs in order, with ``None`` for an
    unmatched side.
    """
    n, m = len(original), len(render)
    cost = np.zeros((n + 1, m + 1))
    # step: 0 = pair, 1 = reference note unmatched, 2 = render note unmatched.
    step = np.zeros_like(cost, dtype=np.uint8)
    cost[:, 0], cost[0, :] = np.arange(n + 1), np.arange(m + 1)
    step[1:, 0], step[0, 1:] = 1, 2
    for i, a in enumerate(original, 1):
        for j, b in enumerate(render, 1):
            cents = abs(a.pitch - b.pitch) * 100
            penalty = np.inf
            if cents <= MAX_PAIR_DISTANCE_CENTS and (allowed is None or allowed(i - 1, j - 1)):
                ratio = abs(np.log((b.end - b.start) / (a.end - a.start)))
                penalty = min(1.75, max(0., cents - 35) / 100) + min(.35, ratio * .2)
            choices = (cost[i - 1, j - 1] + penalty,
                       cost[i - 1, j] + 1, cost[i, j - 1] + 1)
            k = min(range(3), key=choices.__getitem__)
            cost[i, j], step[i, j] = choices[k], k
    # Trace back from the bottom-right corner.
    pairs = []
    while n or m:
        k = int(step[n, m])
        pairs.append((n - 1 if k != 2 else None, m - 1 if k != 1 else None))
        n -= k != 2
        m -= k != 1
    return pairs[::-1]


# Phrase alignment (--align phrase): a pair must sit within 0.25 s of the
# local time map, and the map may drift at most --max-drift seconds from the
# overall offset.
PHRASE_TOLERANCE_S = .25
DEFAULT_MAX_DRIFT_S = 1.
# The time map follows a robust straight-line fit over the anchors within
# 2 s on each side, so it tracks tempo drift but not each note's own timing.
PHRASE_WINDOW_S = 2.


def vote_offset(original, render):
    """The render-minus-reference offset that lines up the most same-pitch notes.

    Every same-pitch (within 60 cents) note pair votes for its start
    difference, in 0.25 s bins. The best bin wins; a tie goes to the smallest
    offset. Returns the median vote in that bin, or ``None``.
    """
    votes = np.array([b.start - a.start for a in original for b in render
                      if abs(a.pitch - b.pitch) < .6])
    if not len(votes):
        return None
    bins = np.round(votes / PHRASE_TOLERANCE_S)
    values, counts = np.unique(bins, return_counts=True)
    best = values[counts == counts.max()]
    centre = best[np.argmin(np.abs(best))]
    return float(np.median(votes[bins == centre]))


class TimeMap:
    """Piecewise-linear render-minus-reference offset through consistent anchors.

    Anchors are matched pairs within 60 cents whose offset is within
    ``max_drift`` of ``overall`` and within 0.25 s of the median of the other
    anchors within 2 s, so an isolated mispairing (for example in a repeat)
    does not bend the map. The map's value at each anchor is a
    Theil-Sen line fitted to the other anchors within 2 s on each side, read
    off at the anchor's own time through the median residual. With fewer
    than three other anchors, it is the median offset of all anchors within
    2 s, this one included. The anchor itself is
    left out, so the map follows gradual drift while each note keeps its own
    timing error. Between anchors the offset
    is interpolated; beyond them it is held constant.
    """

    def __init__(self, original, render, pairs, overall, max_drift):
        anchors = sorted((original[i].start, render[j].start - original[i].start) for i, j in pairs
                         if i is not None and j is not None and abs(original[i].pitch - render[j].pitch) < .6)
        anchors = [a for a in anchors if abs(a[1] - overall) <= max_drift]
        keep = []
        for k, anchor in enumerate(anchors):
            neighbours = [o for m, (t, o) in enumerate(anchors)
                          if m != k and abs(t - anchor[0]) <= PHRASE_WINDOW_S]
            if not neighbours or abs(anchor[1] - np.median(neighbours)) <= PHRASE_TOLERANCE_S:
                keep.append(anchor)
        times = np.array([a[0] for a in keep])
        raw = np.array([a[1] for a in keep])
        smooth = []
        for k, time in enumerate(times):
            # Leave the anchor itself out, so its own timing error stays visible.
            near = (np.abs(times - time) <= PHRASE_WINDOW_S) & (np.arange(len(times)) != k)
            if near.sum() < 3 or not np.ptp(times[near]):
                # Too few for a line: the median offset of the phrase so far.
                smooth.append(np.median(raw[np.abs(times - time) <= PHRASE_WINDOW_S]))
                continue
            slope = stats.theilslopes(raw[near], times[near])[0]
            smooth.append(np.median(raw[near] - slope * (times[near] - time)))
        self.times, self.offsets, self.overall = times, np.array(smooth, dtype=float), overall

    def __call__(self, time):
        if not len(self.times):
            return self.overall
        return float(np.interp(time, self.times, self.offsets))

    def at_render(self, time):
        """The offset at a render-file time (the map read the other way)."""
        if not len(self.times):
            return self.overall
        return float(np.interp(time, self.times + self.offsets, self.offsets))


def align_phrases(original, render, max_drift=DEFAULT_MAX_DRIFT_S):
    """Alignment that follows local tempo changes, within bounds.

    1. ``vote_offset`` estimates the overall offset from the notes' timing,
       so a repeated phrase is paired by where it is played, not only by its
       notes.
    2. ``align`` runs with pairs allowed only within ``max_drift`` of it.
    3. A ``TimeMap`` is fitted through the consistent pairs and ``align``
       runs again, allowing only pairs within 0.25 s of the map. Notes that do
       not fit, such as an uncertain passage, are left unmatched.

    Returns ``(pairs, time_map)``; ``time_map`` is ``None`` when no notes
    share a pitch.
    """
    overall = vote_offset(original, render)
    if overall is None:
        return align(original, render), None
    pairs = align(original, render, lambda i, j:
                  abs(render[j].start - original[i].start - overall) <= max_drift)
    for _ in range(2):
        warp = TimeMap(original, render, pairs, overall, max_drift)
        pairs = align(original, render, lambda i, j: abs(
            render[j].start - original[i].start - warp(original[i].start)) <= PHRASE_TOLERANCE_S)
    return pairs, TimeMap(original, render, pairs, overall, max_drift)


def side_fields(prefix, note, index):
    """Detected-note details for one side of an event row (``None`` when absent)."""
    return {f"{prefix}_note": None if index is None else int(index),
            f"{prefix}_end_s": note.end if note else None,
            f"{prefix}_pitch": note.pitch if note else None,
            f"{prefix}_confidence": note.confidence if note else None}


def compare(reference, rendered, event_map=None, instrument_range=None, alignment="sequence",
            max_drift=DEFAULT_MAX_DRIFT_S):
    """Measure render-minus-reference differences for every aligned pair.

    Timing is made relative to the first matched pair whose pitches agree
    within 60 cents, so a constant lead-in difference is removed. Levels are
    compared after applying the gain that matches the two clips' overall RMS.

    Every event row carries an ``id`` (its position in musical order), the
    detected start, end, pitch and confidence on both sides, the index of each
    note in the analysis' ``notes`` list, and ``reasons`` explaining any review
    flag. With ``event_map`` (from ``read_event_map``), rows also say which
    written event they correspond to; see ``trace``. ``flag_pitches`` adds
    ``pitch_flags`` for likely octave errors and, with ``instrument_range``
    (low and high MIDI pitch), out-of-range notes. Flags never remove notes.

    ``alignment="phrase"`` pairs notes with ``align_phrases``; each matched
    row then also has ``local_offset_s`` and ``warped_onset_ms`` (the attack
    difference after the local time map). ``onset_ms`` always stays the
    unwarped value, measured after the constant offset only.
    """
    original, render = ([Note(**item) for item in x["notes"]] for x in (reference, rendered))
    warp = None
    if alignment == "phrase":
        pairs, warp = align_phrases(original, render, max_drift)
    else:
        pairs = align(original, render)
    anchors = [(i, j) for i, j in pairs if i is not None and j is not None
               and abs(original[i].pitch - render[j].pitch) < .6]
    # Constant offset between the files, taken from the first anchor note when
    # the anchors agree with it — otherwise from the majority cluster's median.
    # One mispaired opening note (a semitone off, or a neighbour) otherwise
    # latches a spurious shift on every later row: on one transcription the
    # first anchor was 1.4 s from the consensus of 260 anchors, and the median
    # anchor offset was -0.07 s. Even a first anchor 30 ms from the median
    # cost 0.09 F1 at a fine grid, because the 50 ms tolerance is tight. When
    # half the anchors cluster within PHRASE_TOLERANCE_S of their median, that
    # median is used. Phrase alignment keeps the first anchor: the spread there
    # is drift, which the local time map absorbs.
    shift = None
    if anchors:
        first = float(render[anchors[0][1]].start - original[anchors[0][0]].start)
        shift = first
        if warp is None:
            offsets = np.array([render[j].start - original[i].start for i, j in anchors])
            centre = float(np.median(offsets))
            cluster = offsets[np.abs(offsets - centre) <= PHRASE_TOLERANCE_S]
            if len(cluster) >= max(3, len(offsets) // 2):
                shift = float(np.median(cluster))
    gain = float(20 * np.log10(reference["rms"] / rendered["rms"]))
    rows = []
    for i, j in pairs:
        a = original[i] if i is not None else None
        b = render[j] if j is not None else None
        row = {"reference_s": a.start if a else None, "render_s": b.start if b else None,
               **side_fields("reference", a, i), **side_fields("render", b, j)}
        if a is None or b is None:
            row["status"] = "extra render event" if a is None else "unmatched reference event"
            row["reasons"] = ["no detected reference event" if a is None
                              else "no detected render event"]
        else:
            cents = (b.pitch - a.pitch) * 100
            # A neighbour with the same pitch means the pairing may have
            # slipped by one note (e.g. repeated notes), so flag for review.
            nearby = ((original, i, b.pitch), (render, j, a.pitch))
            repeated = any(
                abs(notes[k].pitch - pitch) < .5
                for notes, index, pitch in nearby
                for k in (index - 1, index + 1) if 0 <= k < len(notes)
            )
            reasons = []
            if repeated:
                reasons.append("a neighbouring note has the same pitch, so the pairing may have slipped")
            if abs(cents) >= 60:
                reasons.append("pitches differ by 60 cents or more")
            if min(a.confidence, b.confidence) < REVIEW_CONFIDENCE:
                reasons.append(f"tracker confidence below {REVIEW_CONFIDENCE:.2f}")
            row.update(status="matched", pitch_cents=cents,
                       onset_ms=None if shift is None else (b.start - a.start - shift) * 1000,
                       duration_ms=((b.end - b.start) - (a.end - a.start)) * 1000,
                       relative_level_db=float(20 * np.log10(b.rms / a.rms) + gain),
                       reasons=reasons)
            if warp is not None:
                local = warp(a.start)
                row.update(local_offset_s=local, warped_onset_ms=(b.start - a.start - local) * 1000)
        rows.append(row)
    alignment_info = {"method": alignment}
    if alignment == "phrase":
        alignment_info.update(
            max_drift_s=max_drift, tolerance_s=PHRASE_TOLERANCE_S,
            overall_offset_s=warp.overall if warp else None,
            anchors=[[float(t), float(o)] for t, o in zip(warp.times, warp.offsets)] if warp else [])
    result = {"render_minus_reference_offset_s": shift, "render_gain_for_rms_match_db": gain,
              "note_match": note_scores(original, render, shift or 0.), "alignment": alignment_info}
    matches = None
    if event_map is not None:
        matches = match_written(render, event_map)
        rows = trace(rows, event_map, matches, shift)
        result["detector_check"] = check_detector(render, event_map, matches)
    for number, row in enumerate(rows, 1):
        row["id"] = number
        row.setdefault("written", None)
        row.setdefault("written_status", "no event map")
    flag_pitches(rows, {"reference": original, "render": render}, event_map, matches,
                 instrument_range)
    for row in rows:
        if row["status"] == "matched":
            row["review"] = bool(row["reasons"])
    result["events"] = rows
    result["diagnostics"] = diagnostics(rows, original, render, shift, warp)
    return result


def diagnostics(rows, original, render, shift, warp=None):
    """Explain the strict note-match score by pitch, timing, duration and tuning.

    The strict F1 (``note_match``) is left unchanged. This adds:

    - ``tuning_cents``: the median pitch difference of matched pairs, a
      systematic tuning offset (for example a different A4 or temperament).
    - Separate pitch, attack, duration and level statistics for matched pairs.
    - ``causes``: why each reference note does or does not meet the strict
      tolerances (50 cents, 50 ms) in this alignment: ``unmatched``,
      ``pitch`` (outside 50 cents even after removing the tuning),
      ``tuning`` (outside only because of it), ``timing`` (attack outside
      50 ms), ``drift`` (outside 50 ms only before the local time map) or
      ``within tolerance``. A note can count under more than one cause.
    - ``f1_variants``: the mir_eval F1 again after removing the tuning, the
      local drift (phrase alignment only), or both. These are diagnostics
      only; no reported measurement is corrected.
    - ``applied``: every adjustment behind the numbers.
    """
    matched = [r for r in rows if r["status"] == "matched"]

    def stats(key, absolute=False):
        values = np.array([r[key] for r in matched if r.get(key) is not None], dtype=float)
        if not len(values):
            return None
        return {"count": len(values), "median": float(np.median(values)),
                "median_abs": float(np.median(np.abs(values))),
                "max_abs": float(np.max(np.abs(values)))}

    tuning = float(np.median([r["pitch_cents"] for r in matched])) if matched else 0.
    causes = {name: 0 for name in ("unmatched", "pitch", "tuning", "timing", "drift",
                                   "within tolerance")}
    for row in rows:
        if row["reference_s"] is None:
            continue
        if row["status"] != "matched":
            causes["unmatched"] += 1
            continue
        cents, onset = row["pitch_cents"], row["onset_ms"]
        warped = row.get("warped_onset_ms")
        bad_pitch = abs(cents) > PITCH_TOLERANCE_CENTS
        bad_time = onset is None or abs(onset) > ONSET_TOLERANCE_S * 1000
        if bad_pitch:
            causes["tuning" if abs(cents - tuning) <= PITCH_TOLERANCE_CENTS else "pitch"] += 1
        if bad_time:
            causes["drift" if warped is not None and abs(warped) <= ONSET_TOLERANCE_S * 1000
                   else "timing"] += 1
        if not bad_pitch and not bad_time:
            causes["within tolerance"] += 1

    def moved(notes, cents=0., local=False):
        out = []
        for n in notes:
            delta = (warp.at_render(n.start) - (shift or 0.)) if local and warp else 0.
            out.append(Note(n.start - delta, n.end - delta, n.pitch - cents / 100, n.confidence, n.rms))
        return out

    def f1(notes):
        return note_scores(original, notes, shift or 0.)["onset_pitch"]["f1"]

    variants = {"strict": f1(render), "tuning_removed": f1(moved(render, tuning))}
    if warp is not None:
        variants["drift_removed"] = f1(moved(render, local=True))
        variants["tuning_and_drift_removed"] = f1(moved(render, tuning, local=True))
    return {"tuning_cents": tuning if matched else None,
            "pitch_cents": stats("pitch_cents"), "onset_ms": stats("onset_ms"),
            "warped_onset_ms": stats("warped_onset_ms"), "duration_ms": stats("duration_ms"),
            "relative_level_db": stats("relative_level_db"),
            "causes": causes, "f1_variants": variants,
            "applied": {"timing_offset_s": shift, "alignment": "phrase" if warp is not None else "sequence",
                        "local_time_map": warp is not None,
                        "tuning_correction": "diagnostic F1 only; measurements are not corrected"}}


# Suspect pitches (see ``flag_pitches``): an interval counts as an octave
# when it is within 50 cents of 12 or 24 semitones, and an unmatched pair or
# written event is "at the same place" within 100 ms. The tracker searches
# about 120-2400 Hz; notes within a semitone of either end are flagged.
OCTAVE_TOLERANCE_CENTS = 50.
OCTAVE_PLACE_S = .1
TRACKER_LOW, TRACKER_HIGH = 69 + 12 * np.log2(120 / 440), 69 + 12 * np.log2(2400 / 440)


def octaves(cents):
    """Whole octaves (1 or 2) that ``cents`` is close to, or 0."""
    for count in (1, 2):
        if abs(abs(cents) - 1200 * count) <= OCTAVE_TOLERANCE_CENTS:
            return count
    return 0


def flag_pitches(rows, notes, events=None, matches=None, instrument_range=None):
    """Add ``pitch_flags`` (and matching ``reasons``) to rows with suspect pitches.

    Each flag is ``{"kind", "side", "reason", "evidence"}``. Kinds:

    - ``octave_leap``: the note is an octave (or two) away from both
      neighbours on its side, in the same direction.
    - ``octave_counterpart``: an unmatched reference event and an extra render
      event next to each other in the alignment, at the same place, an octave
      apart.
    - ``octave_written``: with an event map, a render detection (or an
      undetected reference note's expected position) has no written event at
      its pitch but one an octave away at the same place.
    - ``instrument_range``: outside ``instrument_range`` by more than 50 cents.
    - ``tracker_limit``: within a semitone of the tracker's 120-2400 Hz range,
      where octave errors are more likely.

    The caller marks matched rows with a flag as ``review``. Notes are never
    removed.
    """
    def add(row, kind, side, reason, **evidence):
        row.setdefault("pitch_flags", []).append(
            {"kind": kind, "side": side, "reason": reason, "evidence": evidence})
        row["reasons"].append(reason)

    for row in rows:
        row.setdefault("pitch_flags", [])
        for side in ("reference", "render"):
            index = row[f"{side}_note"]
            if index is None:
                continue
            pitch, sequence = row[f"{side}_pitch"], notes[side]
            if 0 < index < len(sequence) - 1:
                before = (pitch - sequence[index - 1].pitch) * 100
                after = (pitch - sequence[index + 1].pitch) * 100
                if octaves(before) and octaves(after) and np.sign(before) == np.sign(after):
                    add(row, "octave_leap", side,
                        f"{side} note is {before:+.0f} and {after:+.0f} cents from its neighbours "
                        "(possible octave error)",
                        pitch=pitch, neighbours=[sequence[index - 1].pitch, sequence[index + 1].pitch])
            if instrument_range:
                low, high = instrument_range
                outside = (low - pitch) * 100 if pitch < low else (pitch - high) * 100
                if outside > OCTAVE_TOLERANCE_CENTS:
                    add(row, "instrument_range", side,
                        f"{side} note {note_label(pitch)} is {outside:.0f} cents outside the "
                        f"instrument range {note_label(low)}–{note_label(high)}",
                        pitch=pitch, range=[low, high], cents_outside=outside)
            if pitch - TRACKER_LOW < 1 or TRACKER_HIGH - pitch < 1:
                add(row, "tracker_limit", side,
                    f"{side} note {note_label(pitch)} is near the tracker's 120–2400 Hz limit",
                    pitch=pitch, limits_hz=[120, 2400])
    for first, second in zip(rows, rows[1:]):
        pair = {r["status"]: r for r in (first, second)}
        missing, extra = pair.get("unmatched reference event"), pair.get("extra render event")
        if not (missing and extra):
            continue
        cents = (extra["render_pitch"] - missing["reference_pitch"]) * 100
        place = missing.get("expected_render_s")
        if place is None:
            matched = [r for r in rows[:rows.index(first)] if r["status"] == "matched"]
            place = missing["reference_s"] + (
                matched[-1]["render_s"] - matched[-1]["reference_s"] if matched else 0.)
        if octaves(cents) and abs(extra["render_s"] - place) <= OCTAVE_PLACE_S:
            for row, other, side in ((missing, extra, "reference"), (extra, missing, "render")):
                add(row, "octave_counterpart", side,
                    f"event {other['id']} on the other side is "
                    f"{cents:+.0f} cents away at the same place (possible octave error)",
                    cents=cents, other_reference_s=other["reference_s"], other_render_s=other["render_s"])
    if events:
        for row in rows:
            if row["written"] is not None:
                continue
            side = "render" if row["render_s"] is not None else "reference"
            place = row["render_s"] if side == "render" else row.get("expected_render_s")
            pitch = row[f"{side}_pitch"]
            if place is None or pitch is None:
                continue
            near = [e for e in events if abs(e["time_s"] - place) <= OCTAVE_PLACE_S
                    and octaves((pitch - e["pitch"]) * 100)]
            if near:
                event = min(near, key=lambda e: abs(e["time_s"] - place))
                cents = (pitch - event["pitch"]) * 100
                add(row, "octave_written", side,
                    f"{side} note is {cents:+.0f} cents from the written {note_label(event['pitch'])} "
                    f"at {location(event)} (possible octave error)",
                    cents=cents, written=dict(event))


# --------------------------------------------------------------------------- event maps


def parse_pitch(text):
    """A MIDI number (``69``, ``69.25``) or a note name (``A4``, ``C#5``, ``Bb3``)."""
    text = text.strip()
    try:
        return float(text)
    except ValueError:
        return float(pretty_midi.note_name_to_number(text))


def optional(text, kind=float):
    """Parse an optional CSV cell: blank means ``None``."""
    text = (text or "").strip()
    return kind(text) if text else None


def csv_events(path):
    """Note events from a CSV with ``time_s`` and ``pitch`` columns (see ``read_event_map``)."""
    with path.open(newline="", encoding="utf-8-sig") as source:
        reader = csv.DictReader(source)
        reader.fieldnames = [name.strip().lower() for name in reader.fieldnames or []]
        if not {"time_s", "pitch"} <= set(reader.fieldnames):
            raise ValueError(f"Event map {path.name} needs time_s and pitch columns")
        events = []
        for line, row in enumerate(reader, 2):
            try:
                time, pitch = float(row["time_s"]), parse_pitch(row["pitch"] or "")
                duration = optional(row.get("duration_s"))
                bar, beat = optional(row.get("bar"), int), optional(row.get("beat"))
                if not np.isfinite(time) or time < 0:
                    raise ValueError("time_s must be 0 or more")
                if duration is not None and not (np.isfinite(duration) and duration > 0):
                    raise ValueError("duration_s must be more than 0")
                if not 0 <= pitch <= 127:
                    raise ValueError("pitch must be between 0 and 127")
            except (TypeError, ValueError) as error:
                raise ValueError(f"Event map {path.name} line {line}: {error}") from None
            events.append({"time_s": time, "end_s": None if duration is None else time + duration,
                           "pitch": pitch, "bar": bar, "beat": beat,
                           "part": optional(row.get("part"), str),
                           "voice": optional(row.get("voice"), str), "source": f"line {line}"})
    return events


def bar_beat(time, beats, downbeats):
    """Bar (from 1) and fractional beat (from 1) of ``time`` given pretty_midi beat grids."""
    if not len(downbeats) or time < downbeats[0]:
        return None, None
    bar = int(np.searchsorted(downbeats, time + 1e-6, side="right"))
    index = int(np.searchsorted(beats, time + 1e-6, side="right")) - 1
    first = int(np.searchsorted(beats, downbeats[bar - 1] - 1e-6))
    step = beats[index + 1] - beats[index] if index + 1 < len(beats) else (
        beats[index] - beats[index - 1] if index else 0)
    fraction = (time - beats[index]) / step if step else 0.
    return bar, round(index - first + 1 + fraction, 3)


def midi_events(path):
    """Note events from a MIDI file, e.g. a Dorico MIDI export (see ``read_event_map``)."""
    try:
        midi = pretty_midi.PrettyMIDI(str(path))
    except Exception as error:  # mido and pretty_midi raise many types for bad files
        raise ValueError(f"Cannot read MIDI event map {path.name}: {error}") from error
    beats, downbeats = midi.get_beats(), midi.get_downbeats()
    events = []
    for number, instrument in enumerate(midi.instruments, 1):
        if instrument.is_drum:
            continue
        part = instrument.name.strip() or f"Track {number}"
        for count, n in enumerate(sorted(instrument.notes, key=lambda n: n.start), 1):
            bar, beat = bar_beat(n.start, beats, downbeats)
            events.append({"time_s": float(n.start), "end_s": float(n.end), "pitch": float(n.pitch),
                           "bar": bar, "beat": beat, "part": part, "voice": None,
                           "source": f"{part} note {count}"})
    return events


def read_event_map(path, offset=0.):
    """Read the written note events of the render, for tracing and checking.

    ``path`` is a CSV file or a MIDI file (``.mid``/``.midi``). A CSV needs
    ``time_s`` (seconds from the start of the render file) and ``pitch`` (a
    MIDI number or a note name such as ``C#5``) and may add ``duration_s``,
    ``bar``, ``beat``, ``part`` and ``voice``. A MIDI file supplies times,
    pitches and durations; bar and beat come from its tempo and time
    signatures, the part from the track name, and the voice is unknown.
    ``offset`` seconds are added to every time. Returns events sorted by time.
    """
    path = Path(path)
    events = midi_events(path) if path.suffix.lower() in (".mid", ".midi") else csv_events(path)
    if not events:
        raise ValueError(f"No note events in event map {path.name}")
    for event in events:
        event["time_s"] += offset
        if event["end_s"] is not None:
            event["end_s"] += offset
    return sorted(events, key=lambda e: (e["time_s"], e["pitch"]))


def hertz(pitches):
    return 440. * 2 ** ((np.asarray(pitches, dtype=float) - 69) / 12)


def match_written(notes, events):
    """Pair detected notes with written events: ``{note_index: event_index}``.

    Uses mir_eval's optimal note matching with attacks within 100 ms and
    pitches within 50 cents. Note ends are ignored.
    """
    if not notes or not events:
        return {}
    written = np.array([[e["time_s"], max(e["end_s"] or 0, e["time_s"] + .05)] for e in events])
    detected = np.array([[n.start, n.end] for n in notes])
    pairs = mir_eval.transcription.match_notes(
        written, hertz([e["pitch"] for e in events]), detected, hertz([n.pitch for n in notes]),
        onset_tolerance=MAP_ONSET_TOLERANCE_S, pitch_tolerance=MAP_PITCH_TOLERANCE_CENTS,
        offset_ratio=None)
    return {int(j): int(k) for k, j in pairs}


def trace(rows, events, matches, shift):
    """Attach the corresponding written event to each comparison row.

    ``written_status`` is ``"mapped"`` when a written event is found and
    ``"no mapped written event"`` otherwise. A row with a render detection
    uses that detection's match. A reference event with no detected render
    event looks for an unused written event at the same pitch (within 50
    cents) between the neighbouring render detections; if there is one, the
    note is written but was not detected in the render. Written events left
    over become rows with status ``"undetected written event"``, placed in
    musical order. Returns the new row list.
    """
    used = set(matches.values())
    for row in rows:
        if row["render_note"] is not None:
            k = matches.get(row["render_note"])
            row["written"] = dict(events[k]) if k is not None else None
    for index, row in enumerate(rows):
        if row["render_note"] is not None:
            continue
        before = next((r for r in reversed(rows[:index]) if r["render_s"] is not None), None)
        after = next((r for r in rows[index + 1:] if r["render_s"] is not None), None)
        pair = next((r for r in reversed(rows[:index]) if r["status"] == "matched"), None)
        offset = pair["render_s"] - pair["reference_s"] if pair else shift or 0.
        row["expected_render_s"] = row["reference_s"] + offset
        low = before["render_s"] if before else -np.inf
        high = after["render_s"] if after else np.inf
        candidates = [k for k, e in enumerate(events) if k not in used and low < e["time_s"] < high
                      and abs(e["pitch"] - row["reference_pitch"]) * 100 <= MAP_PITCH_TOLERANCE_CENTS]
        if candidates:
            k = min(candidates, key=lambda k: abs(events[k]["time_s"] - row["expected_render_s"]))
            used.add(k)
            row["written"] = dict(events[k])
        else:
            row["written"] = None
    for row in rows:
        row["written_status"] = "mapped" if row["written"] else "no mapped written event"
        if row["status"] == "matched" and not row["written"]:
            row["reasons"].append("render detection has no mapped written event")
        elif row["status"] == "unmatched reference event" and row["written"]:
            row["reasons"] = ["written event with no detected render event"]
    for k, event in enumerate(events):
        if k in used:
            continue
        written_only = {"reference_s": None, "render_s": None,
                        **side_fields("reference", None, None), **side_fields("render", None, None),
                        "expected_render_s": event["time_s"], "status": "undetected written event",
                        "reasons": ["written event with no detected event on either side"],
                        "written": dict(event), "written_status": "mapped"}
        position = sum(1 for r in rows if render_position(r) <= event["time_s"])
        rows.insert(position, written_only)
    return rows


def render_position(row):
    """Render-file time of a row: the detection, else its expected position."""
    value = row["render_s"] if row["render_s"] is not None else row.get("expected_render_s")
    return -np.inf if value is None else value


def check_detector(notes, events, matches):
    """Score detected render notes against the written events they should show.

    Returns counts and an ``issues`` list in time order. Kinds: ``missed``
    (a written event with no detection), ``merged`` (a written event inside a
    detection matched to another event, e.g. a legato repeated note),
    ``extra`` (a detection with no written event), ``split`` (a detection
    inside a written event already matched, e.g. a note broken in two) and
    ``boundary`` (a matched detection whose attack is more than 30 ms or whose
    end is more than 100 ms from the written event).
    """
    by_event = {k: j for j, k in matches.items()}

    def same(a, b):
        return abs(a - b) * 100 <= MAP_PITCH_TOLERANCE_CENTS

    def end(k):
        later = [e["time_s"] for e in events[k + 1:] if e["time_s"] > events[k]["time_s"]]
        return events[k]["end_s"] or (later[0] if later else np.inf)

    def issue(kind, k=None, j=None, **extra):
        note = notes[j] if j is not None else None
        return {"kind": kind, "written": dict(events[k]) if k is not None else None,
                "detection": j, "detection_s": note.start if note else None,
                "detection_end_s": note.end if note else None,
                "detection_pitch": note.pitch if note else None, **extra}

    issues, onsets, offsets = [], [], []
    for k, j in sorted(by_event.items()):
        onset = (notes[j].start - events[k]["time_s"]) * 1000
        offset = None if events[k]["end_s"] is None else (notes[j].end - events[k]["end_s"]) * 1000
        onsets.append(onset)
        if offset is not None:
            offsets.append(offset)
        if abs(onset) > BOUNDARY_ONSET_MS or (offset is not None and abs(offset) > BOUNDARY_OFFSET_MS):
            issues.append(issue("boundary", k, j, onset_ms=onset, offset_ms=offset))
    for k, event in enumerate(events):
        if k not in by_event:
            host = next((j for j, n in enumerate(notes) if j in matches and
                         n.start < event["time_s"] < n.end and same(n.pitch, event["pitch"])), None)
            issues.append(issue("merged" if host is not None else "missed", k, host))
    for j, n in enumerate(notes):
        if j not in matches:
            host = next((k for k in by_event if events[k]["time_s"] < n.start < end(k)
                         and same(n.pitch, events[k]["pitch"])), None)
            issues.append(issue("split" if host is not None else "extra", host, j))

    def when(item):
        written = item["written"]["time_s"] if item["written"] else np.inf
        return min(written, item["detection_s"] if item["detection_s"] is not None else np.inf)

    issues.sort(key=when)
    kinds = [item["kind"] for item in issues]
    matched = len(by_event)
    precision = matched / len(notes) if notes else 0.
    recall = matched / len(events) if events else 0.
    return {"written_events": len(events), "detections": len(notes), "matched": matched,
            "precision": precision, "recall": recall,
            "f1": 2 * precision * recall / (precision + recall) if matched else 0.,
            "false_negatives": kinds.count("missed") + kinds.count("merged"),
            "false_positives": kinds.count("extra") + kinds.count("split"),
            **{f"{kind}_count": kinds.count(kind) for kind in ("missed", "merged", "extra", "split", "boundary")},
            "median_onset_ms": float(np.median(onsets)) if onsets else None,
            "median_offset_ms": float(np.median(offsets)) if offsets else None,
            "tolerances": {"onset_s": MAP_ONSET_TOLERANCE_S, "pitch_cents": MAP_PITCH_TOLERANCE_CENTS,
                           "boundary_onset_ms": BOUNDARY_ONSET_MS,
                           "boundary_offset_ms": BOUNDARY_OFFSET_MS},
            "issues": issues}


def note_scores(original, render, shift):
    """Score the render's notes against the reference with mir_eval.

    The render is shifted back by ``shift`` seconds first, so a constant
    lead-in difference is not counted as a timing error. Returns precision,
    recall and F1 for onset+pitch matching, and again with offsets required.
    These are the standard note-transcription metrics, useful for checking
    that a new draft is better overall than the previous one.
    """
    def arrays(notes, offset):
        intervals = np.array([[n.start - offset, n.end - offset] for n in notes])
        hertz = 440. * 2 ** ((np.array([n.pitch for n in notes]) - 69) / 12)
        return intervals, hertz

    scores = {}
    for name, ratio in (("onset_pitch", None), ("onset_pitch_offset", OFFSET_RATIO)):
        if not original or not render:
            # Nothing can match; mir_eval rejects empty interval arrays.
            scores[name] = {"precision": 0., "recall": 0., "f1": 0.}
            continue
        ref_intervals, ref_hz = arrays(original, 0.)
        est_intervals, est_hz = arrays(render, shift)
        # mir_eval rejects negative times; moving both lists equally changes no match.
        lowest = min(ref_intervals.min(), est_intervals.min())
        if lowest < 0:
            ref_intervals, est_intervals = ref_intervals - lowest, est_intervals - lowest
        precision, recall, f1, _ = mir_eval.transcription.precision_recall_f1_overlap(
            ref_intervals, ref_hz, est_intervals, est_hz, onset_tolerance=ONSET_TOLERANCE_S,
            pitch_tolerance=PITCH_TOLERANCE_CENTS, offset_ratio=ratio)
        scores[name] = {"precision": float(precision), "recall": float(recall), "f1": float(f1)}
    scores["tolerances"] = {"onset_s": ONSET_TOLERANCE_S, "pitch_cents": PITCH_TOLERANCE_CENTS,
                            "offset_ratio": OFFSET_RATIO, "render_shift_s": shift}
    return scores


def loudness(samples, rate):
    """Integrated loudness in LUFS (ITU-R BS.1770), or None if unmeasurable.

    BS.1770 needs at least 0.4 s of audio and returns -inf for near silence.
    """
    try:
        value = pyloudnorm.Meter(rate).integrated_loudness(samples)
    except ValueError:
        return None
    return float(value) if np.isfinite(value) else None


def level_match(reference_path, reference_range, render_path, render_range, rms_gain_db):
    """Load both selected ranges and choose the render gain for listening.

    The gain matches integrated loudness (LUFS). If loudness cannot be
    measured (clip under 0.4 s or near silence) the overall RMS gain is used
    instead. Returns ``(clips, info)``, where ``clips`` maps ``"reference"``
    and ``"render"`` to ``(rate, samples)``.
    """
    clips = {}
    for label, path, (start, stop) in (("reference", reference_path, reference_range),
                                       ("render", render_path, render_range)):
        rate, samples = read_audio(path)
        clips[label] = (rate, samples[round(start * rate):round(stop * rate)])
    ref_lufs = loudness(clips["reference"][1], clips["reference"][0])
    ren_lufs = loudness(clips["render"][1], clips["render"][0])
    if ref_lufs is not None and ren_lufs is not None:
        method, gain_db = "LUFS", ref_lufs - ren_lufs
    else:
        method, gain_db = "RMS", rms_gain_db
    return clips, {"method": method, "gain_db": float(gain_db),
                   "reference_lufs": ref_lufs, "render_lufs": ren_lufs}


def listening_copies(folder, reference_path, reference_range, render_path, render_range,
                     rms_gain_db):
    """Write the two selected ranges as new WAVs for A/B listening.

    ``reference-clip.wav`` is the reference range unchanged.
    ``render-level-matched.wav`` is the render range with the gain from
    ``level_match`` applied. Both are 32-bit float, so a gain above 0 dB
    cannot clip in the file; the reported peak shows whether playback could.
    Returns details for the report.
    """
    clips, info = level_match(reference_path, reference_range, render_path, render_range,
                              rms_gain_db)
    rate, render = clips["render"]
    matched = render * 10 ** (info["gain_db"] / 20)
    soundfile.write(folder / "reference-clip.wav", clips["reference"][1], clips["reference"][0],
                    subtype="FLOAT")
    soundfile.write(folder / "render-level-matched.wav", matched, rate, subtype="FLOAT")
    return {"files": ["reference-clip.wav", "render-level-matched.wav"], **info,
            "matched_peak": float(np.max(np.abs(matched)))}


def excerpt_windows(rows, index, shift):
    """Reference and render time spans giving one event the same musical context.

    Each span runs from the start of the previous matched pair to the end of
    the next one, so both sides cover the same notes. Without a neighbouring
    pair, the event itself is used; a missing side is estimated from the
    other side (or, for the render, the expected or written position) and the
    constant offset. Padding and clamping are left to the caller.
    """
    row = rows[index]
    shift = shift or 0.
    before = next((r for r in reversed(rows[:index]) if r["status"] == "matched"), None)
    after = next((r for r in rows[index + 1:] if r["status"] == "matched"), None)

    def start(r, side):
        if r[f"{side}_s"] is not None:
            return r[f"{side}_s"]
        if side == "render":
            expected = r.get("expected_render_s")
            return expected if expected is not None else r["reference_s"] + shift
        estimate = r["render_s"] if r["render_s"] is not None else r.get("expected_render_s")
        return estimate - shift

    def end(r, side):
        if r[f"{side}_end_s"] is not None:
            return r[f"{side}_end_s"]
        other = "reference" if side == "render" else "render"
        length = (r[f"{other}_end_s"] - r[f"{other}_s"]) if r[f"{other}_s"] is not None else None
        if length is None and r.get("written") and r["written"]["end_s"] is not None:
            length = r["written"]["end_s"] - r["written"]["time_s"]
        return start(r, side) + (length or .3)

    return {side: (start(before or row, side), end(after or row, side))
            for side in ("reference", "render")}


def write_excerpts(folder, rows, ids, paths, ranges, gain, shift):
    """Write short reference and level-matched render clips for the ``ids`` rows.

    Files go in ``excerpts/`` as ``event-NNN-reference.wav`` and
    ``event-NNN-render.wav`` (32-bit float). The render clip gets the same
    gain as the listening copy (``gain`` is ``level_match`` info). Each row
    gains an ``excerpt`` entry with the files, their source time ranges in
    seconds from the start of each file, and the gain applied.
    """
    audio = {side: read_audio(path) for side, path in paths.items()}
    (folder / "excerpts").mkdir()
    for index, row in enumerate(rows):
        if row["id"] not in ids:
            continue
        info = {"render_gain_db": gain["gain_db"], "gain_method": gain["method"]}
        for side, (start, stop) in excerpt_windows(rows, index, shift).items():
            low, high = ranges[side]
            start, stop = max(low, start - EXCERPT_PAD_S), min(high, stop + EXCERPT_PAD_S)
            rate, samples = audio[side]
            clip = samples[round(start * rate):round(stop * rate)]
            if stop - start < .01 or not len(clip):
                info[side] = None  # the context lies outside the selected range
                continue
            if side == "render":
                clip = clip * 10 ** (gain["gain_db"] / 20)
            name = f"excerpts/event-{row['id']:03d}-{side}.wav"
            soundfile.write(folder / name, clip, rate, subtype="FLOAT")
            info[side] = {"file": name, "range_s": [float(start), float(stop)]}
        row["excerpt"] = info


def midi_selection(notes, min_confidence=None, instrument_range=None):
    """Split notes into ``(kept, excluded)`` for ``write_midi``'s filters."""
    kept, excluded = [], []
    for index, n in enumerate(notes):
        reason = None
        if min_confidence is not None and n["confidence"] < min_confidence:
            reason = f"confidence {n['confidence']:.2f} below {min_confidence:.2f}"
        elif instrument_range and not (instrument_range[0] - .5 <= n["pitch"] <= instrument_range[1] + .5):
            reason = f"{note_label(n['pitch'])} outside the instrument range"
        if reason:
            excluded.append({"note": index, "start": n["start"], "pitch": n["pitch"],
                             "confidence": n["confidence"], "reason": reason})
        else:
            kept.append(n)
    if not kept:
        raise ValueError("--midi filters excluded every note")
    return kept, excluded


def write_midi(path, notes, range_start, program=DEFAULT_MIDI_PROGRAM, min_confidence=None,
               instrument_range=None, tempo=None, meter=None, quantize=None):
    """Write detected notes as a single-track MIDI file for importing into Dorico.

    Times are seconds from the start of the selected range at the MIDI default
    tempo (120 bpm), so the rhythm still needs quantizing in the notation
    program. Pitches are rounded to the nearest semitone (the exact cents are
    in comparison.json). Velocity follows each note's level relative to the
    loudest note: 100 at the loudest, 2 velocity steps per dB, minimum 20.

    Every detected note is written unless a filter is given: notes below
    ``min_confidence``, or more than 50 cents outside ``instrument_range``
    (low and high MIDI pitch), are left out.

    ``tempo`` (beats per minute, a beat being the ``meter``'s lower note) and
    ``meter`` (``(numerator, denominator)``) are written into the file, with
    the range start as bar 1 beat 1. ``quantize`` (in beats, needs ``tempo``)
    moves each start and end to the nearest grid line. Without it, note times
    stay exactly as performed. Returns the choices made, every excluded note
    with its reason and, for each written note, its performed times and cents
    next to what was written, for ``notation-handoff.json``.
    """
    kept, excluded = midi_selection(notes, min_confidence, instrument_range)
    numerator, denominator = meter or (4, 4)
    seconds_per_beat = 60 / tempo if tempo else None
    loudest = max(n["rms"] for n in kept)
    qpm = tempo * 4 / denominator if tempo else 120.
    midi = pretty_midi.PrettyMIDI(initial_tempo=qpm)
    if meter:
        midi.time_signature_changes.append(pretty_midi.TimeSignature(numerator, denominator, 0))
    instrument = pretty_midi.Instrument(program=program)
    handoff, chosen = [], {id(n) for n in kept}
    for index, n in enumerate(notes):
        if id(n) not in chosen:
            continue
        start, end = max(0., n["start"] - range_start), max(0., n["end"] - range_start)
        entry = {"note": index, "start_s": n["start"], "end_s": n["end"], "pitch": n["pitch"],
                 "midi_pitch": int(np.clip(round(n["pitch"]), 0, 127)),
                 "cents": (n["pitch"] - round(n["pitch"])) * 100, "confidence": n["confidence"]}
        if tempo:
            beats = [start / seconds_per_beat, end / seconds_per_beat]
            if quantize:
                first = round(beats[0] / quantize) * quantize
                beats = [first, max(first + quantize, round(beats[1] / quantize) * quantize)]
            written = [b * seconds_per_beat for b in beats]
            entry.update(start_beat=beats[0], end_beat=beats[1],
                         bar=int(beats[0] // numerator) + 1,
                         beat=round(beats[0] % numerator + 1, 6),
                         quantize_shift_ms=(written[0] - start) * 1000)
            start, end = written
        entry.update(written_start_s=start, written_end_s=end)
        handoff.append(entry)
        db = 20 * np.log10(max(n["rms"], 1e-12) / loudest)
        velocity = int(np.clip(round(100 + 2 * db), 20, 127))
        instrument.notes.append(pretty_midi.Note(
            velocity=velocity, pitch=entry["midi_pitch"], start=start, end=end))
    midi.instruments.append(instrument)
    midi.write(str(path))
    return {"file": Path(path).name, "written": len(kept), "detected": len(notes),
            "filters": {"min_confidence": min_confidence, "instrument_range": instrument_range},
            "excluded": excluded, "tempo_bpm": tempo,
            "meter": f"{numerator}/{denominator}" if meter else None,
            "quantize_beats": quantize, "notes": handoff}


def handoff_revision(output, reference_sha256, reference_range):
    """``(revision, previous_folder)`` for a new notation handoff.

    Counts earlier ``notation-handoff.json`` files under ``output`` made
    from the same reference audio and range, so each new MIDI draft is the
    next revision and earlier ones are never overwritten.
    """
    latest, previous = 0, None
    for path in Path(output).glob("comparison-*/notation-handoff.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        reference = data.get("reference", {})
        if reference.get("sha256") == reference_sha256 and reference.get("range") == list(reference_range):
            if data.get("revision", 0) > latest:
                latest, previous = data["revision"], path.parent.name
    return latest + 1, previous


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def priority(row):
    """Sort key for "largest difference first".

    Events without a pair always come first; matched notes rank by their
    largest difference scaled to rough "noticeable" units (50 cents, 100 ms
    of attack or duration, 6 dB). With phrase alignment the attack is taken
    after the local time map.
    """
    if row["status"] != "matched":
        return float("inf")
    onset = row["warped_onset_ms"] if row.get("warped_onset_ms") is not None else row["onset_ms"]
    return max(abs(row["pitch_cents"]) / 50, abs(onset or 0) / 100,
               abs(row["duration_ms"]) / 100, abs(row["relative_level_db"]) / 6)


def selected_flags(events, limit):
    """Ids of up to ``limit`` flagged events (unpaired or ``review``), largest first."""
    flagged = [row for row in events if row["status"] != "matched" or row.get("review")]
    return {row["id"] for row in sorted(flagged, key=priority, reverse=True)[:limit]}


def note_label(pitch, confidence=None):
    """``A4 +12¢`` (optionally with confidence), or ``—`` when there is no note."""
    if pitch is None:
        return "—"
    semitone = int(round(pitch))
    text = f"{pretty_midi.note_number_to_name(semitone)} {(pitch - semitone) * 100:+.0f}¢"
    return text if confidence is None else f"{text} ({confidence:.2f})"


def location(written):
    """Human-readable position of a written event, e.g. ``bar 3 beat 2 · Flute · voice 1``."""
    if not written:
        return "—"
    parts = []
    if written.get("bar") is not None:
        beat = written.get("beat")
        parts.append(f"bar {written['bar']}" + (f" beat {beat:g}" if beat is not None else ""))
    else:
        parts.append(f"{written['time_s']:.3f} s")
    parts += [value for value in (written.get("part"),) if value]
    if written.get("voice"):
        parts.append(f"voice {written['voice']}")
    return " · ".join(parts)


def number(value, digits=1, signed=True):
    return "—" if value is None else format(value, f"{'+' if signed else ''}.{digits}f")


def detector_lines(check, limit=None):
    """Markdown lines summarising a ``check_detector`` result and its issues."""
    lines = [f"- Written events: {check['written_events']}; render detections: "
             f"{check['detections']}; matched: {check['matched']}",
             f"- Precision {check['precision']:.2f}, recall {check['recall']:.2f}, "
             f"F1 {check['f1']:.2f} (attack ±{MAP_ONSET_TOLERANCE_S * 1000:.0f} ms, "
             f"pitch ±{MAP_PITCH_TOLERANCE_CENTS:.0f} cents)",
             f"- False negatives: {check['false_negatives']} ({check['missed_count']} missed, "
             f"{check['merged_count']} merged); false positives: {check['false_positives']} "
             f"({check['extra_count']} extra, {check['split_count']} split)",
             f"- Boundary errors (attack over {BOUNDARY_ONSET_MS:.0f} ms or end over "
             f"{BOUNDARY_OFFSET_MS:.0f} ms): {check['boundary_count']}; median attack "
             f"{number(check['median_onset_ms'])} ms, median end {number(check['median_offset_ms'])} ms"]
    issues = check["issues"][:limit] if limit else check["issues"]
    if issues:
        lines += ["", "| Kind | Written | Written s | Detected s | Detected note | Attack ms | End ms |",
                  "|:--|:--|--:|--:|:--|--:|--:|"]
        for item in issues:
            written = item["written"]
            lines.append("| " + " | ".join([
                item["kind"], location(written),
                number(written["time_s"] if written else None, 3, False),
                number(item["detection_s"], 3, False), note_label(item["detection_pitch"]),
                number(item.get("onset_ms")), number(item.get("offset_ms"))]) + " |")
        if limit and len(check["issues"]) > limit:
            lines.append(f"\n{len(check['issues']) - limit} more issues are in the JSON.")
    return lines


def diagnostic_lines(diag, alignment):
    """Markdown lines for ``diagnostics``: the score explained, with every adjustment."""
    variants = diag["f1_variants"]
    lines = [f"- Strict note match F1 (unchanged baseline): {variants['strict']:.2f}"]
    if diag["tuning_cents"] is not None:
        lines.append(f"- Systematic tuning: {diag['tuning_cents']:+.1f} cents (median of matched "
                     f"pairs); F1 with it removed: {variants['tuning_removed']:.2f}")
    if "drift_removed" in variants:
        lines.append(f"- F1 with local drift removed: {variants['drift_removed']:.2f}; with "
                     f"tuning and drift removed: {variants['tuning_and_drift_removed']:.2f}")
    causes = diag["causes"]
    lines.append("- Reference notes: " + ", ".join(
        f"{count} {name}" for name, count in causes.items() if count) + " (a note can have more than one cause)")
    for key, label, unit in (("pitch_cents", "Pitch", "cents"), ("onset_ms", "Attack", "ms"),
                             ("warped_onset_ms", "Attack after the local time map", "ms"),
                             ("duration_ms", "Duration", "ms"), ("relative_level_db", "Level", "dB")):
        item = diag[key]
        if item:
            lines.append(f"- {label}: median {item['median']:+.1f} {unit}, median size "
                         f"{item['median_abs']:.1f} {unit}, largest {item['max_abs']:.1f} {unit} "
                         f"({item['count']} pairs)")
    applied = diag["applied"]
    method = alignment.get("method", applied["alignment"])
    text = f"constant offset {number(applied['timing_offset_s'], 3)} s; {method} alignment"
    if method == "phrase":
        text += (f" (local time map through {len(alignment.get('anchors', []))} anchors, "
                 f"drift at most ±{alignment['max_drift_s']:g} s, pairs within "
                 f"±{alignment['tolerance_s']:g} s of the map)")
    lines.append(f"- Applied: {text}; tuning removed only for the diagnostic F1. "
                 "Reported cents and ms are not corrected.")
    return lines


def side_text(row, side):
    """One line describing the detected note on ``side`` of an event row."""
    if row[f"{side}_s"] is None:
        expected = row.get("expected_render_s") if side == "render" else None
        return f"no detected {side} event" + (
            f" (expected near {expected:.3f} s)" if expected is not None else "")
    return (f"{row[f'{side}_s']:.3f}–{row[f'{side}_end_s']:.3f} s, "
            f"{note_label(row[f'{side}_pitch'])}, confidence {row[f'{side}_confidence']:.2f}")


def flagged_lines(result, limit):
    """The chronological "Flagged events" section with excerpt links."""
    ids = selected_flags(result["events"], limit)
    if not ids:
        return []
    lines = ["", "## Flagged events in musical order", ""]
    for row in result["events"]:
        if row["id"] not in ids:
            continue
        lines.append(f"**Event {row['id']}** · {row['status']}")
        lines.append(f"- Reference: {side_text(row, 'reference')}")
        lines.append(f"- Render: {side_text(row, 'render')}")
        if row["written_status"] != "no event map":
            written = (f"{location(row['written'])}, {note_label(row['written']['pitch'])} "
                       f"({row['written']['source']})" if row["written"] else row["written_status"])
            lines.append(f"- Written: {written}")
        if row.get("warped_onset_ms") is not None:
            lines.append(f"- Timing: attack {number(row['onset_ms'])} ms after the constant offset, "
                         f"{number(row['warped_onset_ms'])} ms after the local time map "
                         f"(local offset {row['local_offset_s']:+.3f} s)")
        if row.get("reasons"):
            lines.append(f"- Why: {'; '.join(row['reasons'])}")
        excerpt = row.get("excerpt")
        if excerpt:
            links = [f"[{side}]({clip['file']}) {clip['range_s'][0]:.2f}–{clip['range_s'][1]:.2f} s"
                     for side, clip in ((s, excerpt[s]) for s in ("reference", "render")) if clip]
            lines.append(f"- Listen: {' · '.join(links)} (render gain "
                         f"{excerpt['render_gain_db']:+.1f} dB by {excerpt['gain_method']})")
        lines.append("")
    return lines[:-1]


def markdown(result, limit):
    """Render the Markdown summary: header, the ``limit`` largest deltas and flagged events."""
    mapped = "event_map" in result
    lines = ["# Audio comparison", "",
             f"- Reference cache hit: {result['reference_cache_hit']}",
             f"- Render offset at first pitch-matched attack: "
             f"{number(result['render_minus_reference_offset_s'], 3)} s",
             f"- Render gain for RMS comparison: {result['render_gain_for_rms_match_db']:+.1f} dB"]
    for label in ("reference", "render"):
        level = result[label]
        lines.append(f"- {label.capitalize()} peak/RMS: {level['peak']:.4f} / {level['rms']:.4f} (full scale)")
    match = result["note_match"]
    lines.append(f"- Note match F1 (mir_eval, ±{ONSET_TOLERANCE_S * 1000:.0f} ms, "
                 f"±{PITCH_TOLERANCE_CENTS:.0f} cents): {match['onset_pitch']['f1']:.2f}; "
                 f"with note ends: {match['onset_pitch_offset']['f1']:.2f}")
    copies = result.get("listening")
    if copies:
        lines.append(f"- Listening copies: {', '.join(copies['files'])} "
                     f"(render gain {copies['gain_db']:+.1f} dB by {copies['method']}, "
                     f"peak {copies['matched_peak']:.2f})")
    midi = result.get("midi")
    if midi:
        excluded = (f"; {len(midi['excluded'])} excluded by the MIDI filters, see the JSON"
                    if midi["excluded"] else "; no filters" if not any(midi["filters"].values())
                    else "; none excluded")
        lines.append(f"- Reference notes as MIDI: {midi['file']} ({midi['written']} of "
                     f"{midi['detected']} detected notes{excluded})")
        timing = (f"{midi['tempo_bpm']:g} bpm in {midi['meter'] or '4/4'}, "
                  + (f"quantized to {midi['quantize_beats']:g} beat" if midi["quantize_beats"]
                     else "not quantized")) if midi["tempo_bpm"] else "performed timing, no tempo set"
        lines.append(f"- Notation handoff: {midi.get('handoff', 'notation-handoff.json')}, revision "
                     f"{midi.get('revision', 1)} ({timing})")
    for label in ("reference", "render"):
        count = len(result.get(label, {}).get("candidates", []))
        if count:
            lines.append(f"- {label.capitalize()}: {count} fragment(s) shorter than "
                         f"{MIN_NOTE_S * 1000:.0f} ms kept as candidates, not notes (see the JSON)")
    if result.get("instrument_range"):
        low, high = result["instrument_range"]
        lines.append(f"- Instrument range: {note_label(low)}–{note_label(high)} "
                     "(flags only; no notes are removed)")
    if mapped:
        event_map = result["event_map"]
        lines.append(f"- Event map: {event_map['file']} ({len(event_map['events'])} written events, "
                     f"offset {event_map['offset_s']:+.3f} s)")
    header = "| # | Reference s | Render s | Reference note | Render note | Pitch cents | Attack ms | Duration ms | Level dB |"
    rule = "|--:|--:|--:|:--|:--|--:|--:|--:|--:|"
    if mapped:
        header, rule = header + " Written |", rule + ":--|"
    lines.extend(["", header + " Status |", rule + ":--|"])
    for row in sorted(result["events"], key=priority, reverse=True)[:limit]:
        cells = [str(row["id"])]
        cells += [number(row[key], 3, False) for key in ("reference_s", "render_s")]
        cells += [note_label(row.get(f"{side}_pitch")) for side in ("reference", "render")]
        cells += [number(row.get(key)) for key in
                  ("pitch_cents", "onset_ms", "duration_ms", "relative_level_db")]
        if mapped:
            cells.append(location(row["written"]) if row["written"] else row["written_status"])
        cells.append(row["status"] + (" · review" if row.get("review") else ""))
        lines.append("| " + " | ".join(cells) + " |")
    lines.extend(flagged_lines(result, limit))
    if result.get("diagnostics"):
        lines.extend(["", "## What the note match score reflects", "",
                      *diagnostic_lines(result["diagnostics"], result.get("alignment", {}))])
    if result.get("detector_check"):
        lines.extend(["", "## Detector check (render against the event map)", "",
                      *detector_lines(result["detector_check"], limit)])
    lines.extend(["", "Deltas are render minus reference. Timing uses a fixed offset. "
                  "Level is RMS-adjusted for comparison. Review flags are heuristic.", "",
                  "Unmatched events describe detector output. Check the audio and score "
                  "before treating them as missing or extra written notes.", ""])
    return "\n".join(lines)


def check_markdown(result):
    """Markdown report for ``compare.py check``."""
    return "\n".join(["# Detector check", "",
                      f"- Render: {result['render']['file']} "
                      f"({result['render']['range'][0]:.3f}–{result['render']['range'][1]:.3f} s)",
                      f"- Event map: {result['event_map']['file']} "
                      f"(offset {result['event_map']['offset_s']:+.3f} s)",
                      *detector_lines(result["detector_check"]), "",
                      "Missed and merged events are false negatives; extra and split detections "
                      "are false positives. Listen to the render before changing the detector "
                      "or the score.", ""])


# --------------------------------------------------------------------------- MusicXML render
# ``compare.py render SCORE.musicxml`` turns a score into WAV files with additive
# synthesis, so a draft can be compared with a recording without Dorico. It
# measures the score's *content*: the pitch tracker sees clean tones, so what
# is left is note identity and timing, not a sample library's attack, release
# and reverb. The Dorico export is still the final check.

RENDER_RATE = 44100
# Silence left at the end of each note. A repeated pitch needs an audible gap
# (or a level dip of 6 dB or more) to be detected as a new attack, and a steady
# tone has neither, so every note is played slightly short.
RENDER_GAP_S = .03
RENDER_MIN_SOUND_S = .06
RENDER_ATTACK_S = .008
RENDER_RELEASE_S = .012
# A repeated pitch with too little room for a gap gets a level dip instead,
# the way a slurred repeated note is re-articulated: the tracker splits a
# steady note where the level falls 6 dB and comes back within 50 ms. The
# dip is wide enough to read through the tracker's 40 ms RMS window.
RENDER_DIP_FALL_S = .06
RENDER_DIP_RISE_S = .02
RENDER_DIP_GAIN = .20
RENDER_DIP_TOLERANCE_S = .001
RENDER_PEAK = .5
RENDER_TAIL_S = .5
RENDER_TEMPO = 120.
RENDER_STEPS = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
RENDER_HARMONICS = ((1, 1.), (2, .5), (3, .3), (4, .15), (5, .08))


def musicxml_pitch(element):
    """MIDI pitch of a ``<note>`` element, or ``None`` for a rest or unpitched note."""
    pitch = element.find("pitch")
    if pitch is None:
        return None
    step, octave = pitch.findtext("step"), pitch.findtext("octave")
    if step not in RENDER_STEPS or octave is None:
        return None
    return int(round(12 * (int(octave) + 1) + RENDER_STEPS[step] + float(pitch.findtext("alter") or 0)))


def musicxml_parts(path):
    """Read a score-partwise MusicXML file into notes in quarter-note time.

    Returns ``(parts, tempo)``: a list of ``{"id", "name", "notes"}`` where each
    note is ``{"start_q", "end_q", "pitch", "bar", "beat", "voice"}`` in quarter
    notes from the start of the score, and the tempo map as ``[(quarter, bpm)]``.
    ``<backup>`` and ``<forward>`` move the cursor, ``<chord>`` notes share the
    previous onset, and tied notes are merged into one note.
    """
    path = Path(path)
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as error:
        raise ValueError(f"Cannot read MusicXML {path.name}: {error}") from error
    if root.tag != "score-partwise":
        raise ValueError(f"MusicXML {path.name} is not a score-partwise score")
    names = {}
    for score_part in root.findall("part-list/score-part"):
        names[score_part.get("id")] = ((score_part.findtext("part-name") or "").strip()
                                       or score_part.get("id") or "part")
    tempo = []
    parts = []
    for part in root.findall("part"):
        divisions, cursor, beat_quarters, bar_quarters = 1, 0., 1., None
        notes, open_ties, last_start, problems = [], {}, None, []
        for number, measure in enumerate(part.findall("measure"), 1):
            measure_start, top = cursor, cursor
            for element in measure:
                if element.tag == "attributes":
                    divisions = int(element.findtext("divisions") or divisions)
                    beat_type = element.findtext("time/beat-type")
                    if beat_type:
                        beat_quarters = 4. / int(beat_type)
                    beats = element.findtext("time/beats")
                    if beat_type and beats:
                        bar_quarters = int(beats) * beat_quarters
                elif element.tag == "direction":
                    sound = element.find("sound")
                    if sound is not None and sound.get("tempo"):
                        tempo.append((cursor, float(sound.get("tempo"))))
                elif element.tag == "sound":
                    # Dorico's MusicXML export writes <sound tempo> straight
                    # under <measure> (after a <backup>), not inside a
                    # <direction>. Reading only directions rendered a 138 BPM
                    # export at the 120 BPM default, shifting every note.
                    if element.get("tempo"):
                        tempo.append((cursor, float(element.get("tempo"))))
                elif element.tag == "backup":
                    cursor -= int(element.findtext("duration") or 0) / divisions
                elif element.tag == "forward":
                    cursor += int(element.findtext("duration") or 0) / divisions
                    top = max(top, cursor)
                elif element.tag == "note":
                    length = int(element.findtext("duration") or 0) / divisions
                    if element.find("chord") is not None and last_start is not None:
                        start = last_start
                    else:
                        start = last_start = cursor
                        cursor += length
                        top = max(top, cursor)
                    pitch = musicxml_pitch(element)
                    if pitch is None or length <= 0:
                        continue
                    ties = {tie.get("type") for tie in element.findall("tie")}
                    if "stop" in ties and pitch in open_ties:
                        notes[open_ties[pitch]]["end_q"] = max(notes[open_ties[pitch]]["end_q"],
                                                               start + length)
                        if "start" not in ties:
                            del open_ties[pitch]
                        continue
                    notes.append({"start_q": start, "end_q": start + length, "pitch": pitch,
                                  "bar": number,
                                  "beat": round(1 + (start - measure_start) / beat_quarters, 3),
                                  "voice": element.findtext("voice")})
                    if "start" in ties:
                        open_ties[pitch] = len(notes) - 1
            cursor = top
            # A measure whose voices do not sum to the bar length shifts every
            # later note, so it is reported rather than silently rendered.
            if bar_quarters is not None and abs((top - measure_start) - bar_quarters) > 1e-6:
                problems.append({"bar": number, "expected_q": bar_quarters,
                                 "got_q": round(top - measure_start, 4)})
        if notes:
            parts.append({"id": part.get("id") or f"P{len(parts) + 1}",
                          "name": names.get(part.get("id"), part.get("id") or "part"),
                          "notes": sorted(notes, key=lambda n: (n["start_q"], n["pitch"])),
                          "measure_problems": problems})
    if not parts:
        raise ValueError(f"No notes in MusicXML {path.name}")
    tempo = sorted(tempo) or [(0., RENDER_TEMPO)]
    if tempo[0][0] > 0:
        tempo.insert(0, (0., RENDER_TEMPO))
    return parts, tempo


def seconds_at(tempo, quarter):
    """Seconds from the start of the score at a quarter-note position."""
    seconds, last_q, bpm = 0., 0., tempo[0][1]
    for position, value in tempo:
        if position >= quarter:
            break
        seconds += (position - last_q) * 60. / bpm
        last_q, bpm = position, value
    return seconds + (quarter - last_q) * 60. / bpm


def repeated_boundaries(notes):
    """Times where a note is followed immediately by another at the same pitch."""
    ordered = sorted(notes, key=lambda n: (n["start_s"], n["pitch"]))
    return [following["start_s"] for previous, following in zip(ordered, ordered[1:])
            if following["pitch"] == previous["pitch"]
            and abs(following["start_s"] - previous["end_s"]) <= RENDER_DIP_TOLERANCE_S]


def apply_dips(samples, boundaries, rate=RENDER_RATE):
    """Lower the level around each repeated-pitch boundary so the tracker hears a reattack."""
    for boundary in boundaries:
        centre = int(round(boundary * rate))
        fall = int(round(RENDER_DIP_FALL_S * rate))
        rise = int(round(RENDER_DIP_RISE_S * rate))
        first, last = max(0, centre - fall), min(len(samples), centre + rise)
        if last <= first:
            continue
        offsets = (np.arange(first, last) - centre) / rate
        shape = np.where(offsets < 0,
                         1 - (1 - RENDER_DIP_GAIN) * (offsets + RENDER_DIP_FALL_S) / RENDER_DIP_FALL_S,
                         RENDER_DIP_GAIN + (1 - RENDER_DIP_GAIN) * offsets / RENDER_DIP_RISE_S)
        samples[first:last] *= np.clip(shape, RENDER_DIP_GAIN, 1.)
    return samples


def synthesize(notes, end_s, rate=RENDER_RATE, gap=RENDER_GAP_S):
    """Additive-synthesis audio for note events with ``start_s``, ``end_s`` and ``pitch``.

    Each note is a steady harmonic tone with a short attack and release, played
    ``gap`` seconds short (never shorter than ``RENDER_MIN_SOUND_S``), so the
    tracker hears a fresh attack for every written note. A repeated pitch keeps
    its full length and gets a level dip at the boundary instead (``apply_dips``),
    because a gap long enough to read as silence would leave a short note with
    too little sound to detect. Peaks are scaled to ``RENDER_PEAK``.
    """
    samples = np.zeros(int(round(rate * end_s)))
    boundaries = repeated_boundaries(notes)
    for note in notes:
        start, end = note["start_s"], note["end_s"]
        length = end - start
        if not any(abs(end - boundary) <= RENDER_DIP_TOLERANCE_S for boundary in boundaries):
            length = max(length - gap, min(length, RENDER_MIN_SOUND_S))
        first = int(round(start * rate))
        count = min(int(round(length * rate)), len(samples) - first)
        if count <= 0:
            continue
        t = np.arange(count) / rate
        frequency = 440. * 2 ** ((note["pitch"] - 69) / 12)
        wave = sum(weight * np.sin(2 * np.pi * k * frequency * t)
                   for k, weight in RENDER_HARMONICS if k * frequency < rate / 2)
        envelope = np.minimum(1., t / RENDER_ATTACK_S) * np.minimum(1., (length - t) / RENDER_RELEASE_S)
        samples[first:first + count] += envelope * wave
    apply_dips(samples, boundaries, rate)
    peak = np.max(np.abs(samples)) if len(samples) else 0.
    return samples * (RENDER_PEAK / peak) if peak > 0 else samples


def render_events(part):
    """Event-map rows for one rendered part, in the columns ``read_event_map`` takes."""
    return [{"time_s": round(n["start_s"], 4), "pitch": n["pitch"],
             "duration_s": round(n["end_s"] - n["start_s"], 4),
             "bar": n["bar"], "beat": n["beat"], "part": part["name"], "voice": n["voice"]}
            for n in part["notes"]]


def render_score(path, gap=RENDER_GAP_S, end=None):
    """Render a MusicXML score to per-part note events in seconds.

    Returns ``{"parts": [{"id", "name", "slug", "notes"}], "tempo": tempo map,
    "end_s": seconds}``. ``notes`` carry ``start_s``, ``end_s``, ``pitch``, ``bar``,
    ``beat`` and ``voice``.
    """
    parts, tempo = musicxml_parts(path)
    used, rendered = {}, []
    for part in parts:
        slug = "".join(c if c.isalnum() else "-" for c in part["name"].lower()).strip("-") or part["id"]
        used[slug] = used.get(slug, 0) + 1
        if used[slug] > 1:
            slug = f"{slug}-{part['id'].lower()}"
        notes = [{**n, "start_s": seconds_at(tempo, n["start_q"]),
                  "end_s": seconds_at(tempo, n["end_q"])} for n in part["notes"]]
        rendered.append({"id": part["id"], "name": part["name"], "slug": slug, "notes": notes})
    last = max(n["end_s"] for part in rendered for n in part["notes"])
    return {"parts": rendered, "tempo": tempo,
            "end_s": last + RENDER_TAIL_S if end is None else end,
            "measure_problems": [problem for part in parts for problem in part["measure_problems"]]}


def render_main(argv):
    """``compare.py render SCORE.musicxml``: synthesize a score to WAV without Dorico.

    Writes a new folder under ``--output`` with one WAV per part, a mix, an
    events CSV per part (for ``compare.py check`` and ``--event-map``) and
    ``render.json``. Prints the folder path.
    """
    parser = argparse.ArgumentParser(
        prog="compare.py render",
        description="Synthesize a MusicXML score to WAV files without Dorico, for tuning a "
                    "draft against the recording before the Dorico export.")
    parser.add_argument("score", type=Path, help="score-partwise MusicXML file")
    parser.add_argument("--output", type=Path, default=Path("outputs"))
    parser.add_argument("--gap", type=float, default=RENDER_GAP_S, metavar="SECONDS",
                        help=f"silence left at the end of each note (default {RENDER_GAP_S})")
    parser.add_argument("--end", type=float, metavar="SECONDS",
                        help="length of the render; default is the last note end plus a tail")
    args = parser.parse_args(argv)
    try:
        if not (np.isfinite(args.gap) and 0 <= args.gap < 1):
            raise ValueError("--gap must be 0 or more and under 1 second")
        if args.end is not None and not (np.isfinite(args.end) and args.end > 0):
            raise ValueError("--end must be more than 0 seconds")
        score = render_score(args.score, args.gap, args.end)
        for problem in score["measure_problems"]:
            print(f"warning: bar {problem['bar']} sums to {problem['got_q']} quarter notes, "
                  f"not {problem['expected_q']}", file=sys.stderr)
        folder = new_folder(args.output, "render-")
        mix = np.zeros(int(round(RENDER_RATE * score["end_s"])))
        files = {"mix": f"{args.score.stem}-mix.wav"}
        for part in score["parts"]:
            audio = synthesize(part["notes"], score["end_s"], gap=args.gap)
            mix += audio
            wav = f"{args.score.stem}-{part['slug']}.wav"
            soundfile.write(folder / wav, audio, RENDER_RATE, subtype="PCM_16")
            files[part["id"]] = wav
            events = f"{args.score.stem}-{part['slug']}-events.csv"
            with (folder / events).open("w", newline="", encoding="utf-8") as target:
                writer = csv.DictWriter(target, ["time_s", "pitch", "duration_s", "bar", "beat",
                                                 "part", "voice"])
                writer.writeheader()
                writer.writerows(render_events(part))
            part["events"] = events
            print(f"{part['name']}: {len(part['notes'])} notes, {wav}")
        peak = np.max(np.abs(mix)) if len(mix) else 0.
        soundfile.write(folder / files["mix"], mix * (RENDER_PEAK / peak) if peak > 0 else mix,
                        RENDER_RATE, subtype="PCM_16")
        (folder / "render.json").write_text(json.dumps({
            "score": args.score.name, "tempo": score["tempo"], "end_s": score["end_s"],
            "gap_s": args.gap, "files": files,
            "measure_problems": score["measure_problems"],
            "parts": [{k: part[k] for k in ("id", "name", "events")}
                      | {"notes": len(part["notes"])} for part in score["parts"]]},
            indent=2, allow_nan=False), encoding="utf-8")
        print(folder)
    except (OSError, ValueError) as error:
        parser.exit(2, f"Render failed: {error}\n")


def check_ranges(*ranges):
    for start, end in ranges:
        if not np.isfinite(start) or start < 0 or (end is not None and (not np.isfinite(end) or end <= start)):
            raise ValueError("Ranges require finite seconds with 0 <= start < end")


def new_folder(output, prefix):
    output.mkdir(parents=True, exist_ok=True)
    # mkdtemp gives every run its own uniquely named folder.
    return Path(tempfile.mkdtemp(prefix=prefix, dir=output))


def check_main(argv):
    """``compare.py check RENDER EVENTS``: score the detector on a render with known notes."""
    parser = argparse.ArgumentParser(
        prog="compare.py check",
        description="Check the note detector on a render against its known written events.")
    parser.add_argument("render", type=Path)
    parser.add_argument("event_map", type=Path, metavar="events",
                        help="CSV (time_s, pitch, ...) or MIDI file of the written notes")
    parser.add_argument("--render-start", type=float, default=0.)
    parser.add_argument("--render-end", type=float)
    parser.add_argument("--event-map-offset", type=float, default=0.)
    parser.add_argument("--cache", type=Path, default=Path("work/cache"))
    parser.add_argument("--output", type=Path, default=Path("outputs"))
    args = parser.parse_args(argv)
    try:
        check_ranges((args.render_start, args.render_end))
        events = read_event_map(args.event_map, args.event_map_offset)
        data, _ = analyze(args.render, args.render_start, args.render_end, args.cache)
        notes = [Note(**item) for item in data["notes"]]
        result = {"render": {"file": args.render.name,
                             **{k: data[k] for k in ("range", "notes", "candidates")}},
                  "event_map": {"file": args.event_map.name, "offset_s": args.event_map_offset,
                                "events": events},
                  "detector_check": check_detector(notes, events, match_written(notes, events))}
        folder = new_folder(args.output, "detector-check-")
        (folder / "detector-check.json").write_text(json.dumps(result, indent=2, allow_nan=False),
                                                    encoding="utf-8")
        (folder / "detector-check.md").write_text(check_markdown(result), encoding="utf-8")
        print(folder / "detector-check.md")
    except (OSError, ValueError) as error:
        parser.exit(2, f"Detector check failed: {error}\n")


def main(argv=None):
    """Parse arguments, run the comparison and print the Markdown report path.

    ``compare.py check …`` runs ``check_main`` instead. Exits with status 2
    and a one-line message on bad input or file errors.
    """
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["check"]:
        return check_main(argv[1:])
    if argv[:1] == ["render"]:
        return render_main(argv[1:])
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        epilog="Subcommands: 'compare.py check RENDER EVENTS' scores the note detector on a "
               "render against its known written notes; 'compare.py render SCORE.musicxml' "
               "synthesizes a MusicXML score to WAV without Dorico.")
    parser.add_argument("reference", type=Path)
    parser.add_argument("render", type=Path)
    # Starts default to 0 s; ends default to the end of each file.
    for name in ("reference-start", "reference-end", "render-start", "render-end"):
        parser.add_argument(f"--{name}", type=float, default=0. if name.endswith("start") else None)
    parser.add_argument("--limit", type=int, default=12)
    parser.add_argument("--cache", type=Path, default=Path("work/cache"))
    parser.add_argument("--output", type=Path, default=Path("outputs"))
    parser.add_argument("--no-listening-copy", action="store_true",
                        help="skip writing reference-clip.wav and render-level-matched.wav")
    parser.add_argument("--excerpts", action="store_true",
                        help="write short level-matched clips for each flagged event in the report")
    parser.add_argument("--event-map", type=Path,
                        help="CSV or MIDI file of the render's written notes, to locate events "
                             "by bar, beat, part and voice")
    parser.add_argument("--event-map-offset", type=float, default=0.,
                        help="seconds added to every event-map time (default: 0)")
    parser.add_argument("--midi", action="store_true",
                        help="also write the reference's detected notes as reference-notes.mid")
    parser.add_argument("--midi-program", type=int, default=DEFAULT_MIDI_PROGRAM,
                        help="General MIDI program for --midi, 0-127 (default: 73, Flute)")
    parser.add_argument("--midi-min-confidence", type=float,
                        help="leave notes below this tracker confidence (0-1) out of the MIDI file")
    parser.add_argument("--midi-skip-out-of-range", action="store_true",
                        help="leave notes outside --instrument-range out of the MIDI file")
    parser.add_argument("--midi-tempo", type=float, metavar="BPM",
                        help="tempo written into the MIDI file; a beat is the --midi-meter's lower note")
    parser.add_argument("--midi-meter", metavar="N/D", help="time signature for the MIDI file, e.g. 3/4")
    parser.add_argument("--midi-quantize", metavar="BEATS",
                        help="move MIDI note starts and ends to this grid, in beats (e.g. 0.25 or 1/3); "
                             "needs --midi-tempo")
    parser.add_argument("--align", choices=("sequence", "phrase"), default="sequence",
                        help="note pairing: sequence (default) or phrase, which follows local "
                             "tempo changes")
    parser.add_argument("--max-drift", type=float, default=DEFAULT_MAX_DRIFT_S, metavar="SECONDS",
                        help="largest local timing drift --align phrase follows (default: 1)")
    parser.add_argument("--instrument-range", nargs=2, metavar=("LOW", "HIGH"),
                        help="lowest and highest pitch (e.g. C4 D7 or 60 98); notes outside "
                             "are flagged for review, never removed")
    args = parser.parse_args(argv)
    try:
        check_ranges((args.reference_start, args.reference_end), (args.render_start, args.render_end))
        if args.limit < 1:
            raise ValueError("--limit must be positive")
        if not 0 <= args.midi_program <= 127:
            raise ValueError("--midi-program must be between 0 and 127")
        if not np.isfinite(args.event_map_offset):
            raise ValueError("--event-map-offset must be a finite number of seconds")
        instrument_range = None
        if args.instrument_range:
            try:
                instrument_range = [parse_pitch(value) for value in args.instrument_range]
            except ValueError:
                raise ValueError("--instrument-range needs two pitches such as C4 D7") from None
            if not instrument_range[0] < instrument_range[1]:
                raise ValueError("--instrument-range LOW must be below HIGH")
        if args.midi_min_confidence is not None and not 0 <= args.midi_min_confidence <= 1:
            raise ValueError("--midi-min-confidence must be between 0 and 1")
        if args.midi_skip_out_of_range and not instrument_range:
            raise ValueError("--midi-skip-out-of-range needs --instrument-range")
        if not (np.isfinite(args.max_drift) and args.max_drift > 0):
            raise ValueError("--max-drift must be more than 0 seconds")
        if args.midi_tempo is not None and not (np.isfinite(args.midi_tempo) and args.midi_tempo > 0):
            raise ValueError("--midi-tempo must be more than 0")
        meter = None
        if args.midi_meter:
            try:
                meter = tuple(int(part) for part in args.midi_meter.split("/"))
                if len(meter) != 2 or meter[0] < 1 or meter[1] < 1 or meter[1] & (meter[1] - 1):
                    raise ValueError
            except ValueError:
                raise ValueError("--midi-meter must look like 3/4, with a power of 2 below") from None
        quantize = None
        if args.midi_quantize:
            try:
                quantize = float(Fraction(args.midi_quantize))
            except (ValueError, ZeroDivisionError):
                quantize = 0
            if not quantize > 0:
                raise ValueError("--midi-quantize must be a number of beats such as 0.25 or 1/3")
            if args.midi_tempo is None:
                raise ValueError("--midi-quantize needs --midi-tempo")
        events = read_event_map(args.event_map, args.event_map_offset) if args.event_map else None
        reference, hit = analyze(args.reference, args.reference_start, args.reference_end, args.cache)
        rendered, _ = analyze(args.render, args.render_start, args.render_end, args.cache)
        if args.midi:
            # Check the filters before any output folder exists.
            midi_selection(reference["notes"], args.midi_min_confidence,
                           instrument_range if args.midi_skip_out_of_range else None)
        result = compare(reference, rendered, events, instrument_range, args.align, args.max_drift)
        result["instrument_range"] = instrument_range
        result["reference_cache_hit"] = hit
        for label, path, data in (("reference", args.reference, reference), ("render", args.render, rendered)):
            result[label] = {"file": path.name, **{k: data[k] for k in ("range", "peak", "rms", "notes")},
                             "candidates": data["candidates"]}
        if events is not None:
            result["event_map"] = {"file": args.event_map.name, "offset_s": args.event_map_offset,
                                   "events": events}
        folder = new_folder(args.output, "comparison-")
        if not args.no_listening_copy:
            result["listening"] = listening_copies(
                folder, args.reference, reference["range"], args.render, rendered["range"],
                result["render_gain_for_rms_match_db"])
        if args.excerpts:
            gain = result.get("listening") or level_match(
                args.reference, reference["range"], args.render, rendered["range"],
                result["render_gain_for_rms_match_db"])[1]
            write_excerpts(folder, result["events"], selected_flags(result["events"], args.limit),
                           {"reference": args.reference, "render": args.render},
                           {"reference": reference["range"], "render": rendered["range"]},
                           gain, result["render_minus_reference_offset_s"])
        if args.midi:
            sha = file_sha256(args.reference)
            revision, previous = handoff_revision(args.output, sha, reference["range"])
            midi = write_midi(
                folder / "reference-notes.mid", reference["notes"], reference["range"][0],
                args.midi_program, args.midi_min_confidence,
                instrument_range if args.midi_skip_out_of_range else None,
                args.midi_tempo, meter, quantize)
            handoff = {"revision": revision, "previous": previous,
                       "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       "reference": {"file": args.reference.name, "sha256": sha,
                                     "range": list(reference["range"])},
                       "midi_file": midi["file"],
                       "time_zero": "start of the reference range = bar 1 beat 1 in the MIDI file",
                       **{k: midi[k] for k in ("tempo_bpm", "meter", "quantize_beats", "filters",
                                               "excluded", "notes")},
                       "candidates_not_written": len(reference["candidates"])}
            (folder / "notation-handoff.json").write_text(
                json.dumps(handoff, indent=2, allow_nan=False), encoding="utf-8")
            result["midi"] = {**{k: v for k, v in midi.items() if k != "notes"},
                              "handoff": "notation-handoff.json", "revision": revision,
                              "previous_revision": previous}
        (folder / "comparison.json").write_text(json.dumps(result, indent=2, allow_nan=False), encoding="utf-8")
        (folder / "comparison.md").write_text(markdown(result, args.limit), encoding="utf-8")
        print(folder / "comparison.md")
    except (OSError, ValueError) as error:
        parser.exit(2, f"Comparison failed: {error}\n")


if __name__ == "__main__":
    main()
