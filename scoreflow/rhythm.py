"""Estimate beats, meter, bar lines and key from performed notes and optional audio analysis."""

from __future__ import annotations

import numpy as np
from scipy.signal import find_peaks

from .audio_rhythm import TONNETZ_PHI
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


def collapse_attacks(notes, window_s=0.045, weights=None):
    """Group simultaneous chord tones into single rhythmic attack events."""
    order = sorted(range(len(notes)), key=lambda i: notes[i]["start_s"])
    groups = []
    cluster = []
    for idx in order:
        if cluster and notes[idx]["start_s"] - notes[cluster[0]]["start_s"] > window_s:
            groups.append(cluster)
            cluster = []
        cluster.append(idx)
    if cluster:
        groups.append(cluster)
    collapsed = []
    for group in groups:
        starts = [notes[i]["start_s"] for i in group]
        ends = [notes[i]["end_s"] for i in group]
        vels = [float(weights[i]) if weights is not None else float(max(1, notes[i]["velocity"])) for i in group]
        pitches = [notes[i]["pitch"] for i in group if not notes[i]["is_drum"]]
        collapsed.append({
            "start_s": float(np.median(starts)),
            "end_s": float(np.median(ends)),
            "max_end_s": float(max(ends)),
            "velocity": float(max(vels)),
            "is_drum": all(notes[i]["is_drum"] for i in group),
            "size": len(group),
            "low_pitch": float(min(pitches)) if pitches else 60.0,
            "pitches": pitches,
        })
    return collapsed


def _best_steady_phase(times, weights, period):
    """Return ``(phase_s, fit_score)`` maximizing Gaussian alignment to ``period``."""
    offsets = np.arange(100) / 100.0
    distance = (times[:, None] / period - offsets + .5) % 1 - .5
    fit = np.exp(-.5 * (distance / .08) ** 2)
    scores = weights @ fit
    best_i = int(np.argmax(scores))
    start = float(offsets[best_i] * period)
    if start > period * .9:
        start -= period
    return start, float(scores[best_i] / max(float(weights.sum()), 1e-9))


def _evaluate_tempo_pool(notes, collapsed, ranked_tempos, audio_rhythm=None):
    """Evaluate MIDI and optional audio tempo candidates, resolving half/double/compound ambiguities."""
    if len(collapsed) < 8:
        return None
    g_times = np.array([g["start_s"] for g in collapsed], dtype=np.float64)
    g_ends = np.array([g["end_s"] for g in collapsed], dtype=np.float64)
    g_durs = np.maximum(0.02, g_ends - g_times)
    g_weights = np.array([g["velocity"] * (1.6 if g["is_drum"] else 1.0) for g in collapsed], dtype=np.float64)
    iois = np.diff(g_times)
    iois = iois[iois >= 0.04]
    median_ioi = float(np.median(iois)) if len(iois) else 0.5

    # Build collapsed-attack tempo spectrum (prevents dense chords from dominating).
    collapsed_ranked = rank_tempos(g_times, g_weights)
    seed_bpms = [bpm for bpm, _ in ranked_tempos[:5]] + [bpm for bpm, _ in collapsed_ranked[:5]]
    audio_bpm = None
    audio_conf = 0.0
    if audio_rhythm and audio_rhythm.get("qpm"):
        audio_bpm = float(audio_rhythm["qpm"])
        audio_conf = float(audio_rhythm.get("confidence", {}).get("tempo", 0.5))
        seed_bpms.append(audio_bpm)
        seed_bpms.extend(float(b) for b in audio_rhythm.get("tempo_candidates", [])[:3])

    # Include octave and 3:4 / 4:3 / 3:2 compound-meter relatives (e.g. 133.3 <-> 100, 105 <-> 140).
    pool = []
    for b in seed_bpms:
        for mult in (0.5, 0.75, 1.0, 4.0 / 3.0, 1.5, 2.0):
            cand = b * mult
            if 55.0 <= cand <= 185.0 and not any(abs(cand - prev) < 1.5 for prev in pool):
                pool.append(cand)
    if not pool:
        return None

    # Precompute MIDI spectral strength lookup from collapsed attacks.
    max_spec = max((s for _, s in collapsed_ranked), default=1.0)
    def spec_support(bpm):
        best = 0.0
        for b, s in collapsed_ranked:
            if abs(b - bpm) <= 2.5:
                best = max(best, s / max(max_spec, 1e-9))
        return best

    results = []
    for cand in pool:
        period = 60.0 / cand
        phase_s, phase_fit = _best_steady_phase(g_times, g_weights, period)
        pos = (g_times - phase_s) / period
        err16 = misfit(pos)  # RMS error to 16th-note grid (random = 0.072)
        err8 = float(np.sqrt(np.mean((pos - np.round(pos * 2.0) / 2.0) ** 2)))
        # Fraction of note attacks landing near 16th grid points (within 10% of a beat).
        on16 = float(np.mean(np.abs(pos - np.round(pos * 4.0) / 4.0) <= 0.09))
        # Fraction of note durations near simple beat fractions (0.25, 0.5, 0.75, 1, 1.5, 2...).
        dur_beats = g_durs / period
        dur_fit = float(np.mean(np.abs(dur_beats - np.round(dur_beats * 4.0) / 4.0) <= 0.10))

        # Grid tightness score (dominant cue: wrong tempos/harmonics like 133.3 for 100 fail this).
        grid_score = max(0.0, 1.0 - err16 / 0.065)
        # Double-time guard: if cand > 130 and attacks mostly fall on whole beats (few sub-beat events),
        # prefer the half-tempo unless the piece genuinely has fast subdivisions.
        ioi_beats = median_ioi / period
        octave_pen = 0.0
        if cand > 125.0 and ioi_beats > 0.78:
            octave_pen += 0.22 * min(1.0, (ioi_beats - 0.78) / 0.5)
        if cand < 65.0 and ioi_beats < 0.28:
            octave_pen += 0.18 * min(1.0, (0.28 - ioi_beats) / 0.15)
        # Mild perceptual tactus prior centered at 105 BPM.
        prior = 1.0 - 0.14 * abs(np.log2(cand / 105.0))

        audio_bonus = 0.0
        if audio_bpm is not None and err16 <= 0.045:
            rel = abs(cand - audio_bpm) / max(audio_bpm, 1.0)
            if rel < 0.03:
                audio_bonus = 0.16 * audio_conf * grid_score
            elif abs(cand - 2.0 * audio_bpm) / max(2.0 * audio_bpm, 1.0) < 0.03 or abs(cand - 0.5 * audio_bpm) / max(0.5 * audio_bpm, 1.0) < 0.03:
                audio_bonus = 0.05 * audio_conf * grid_score

        total = (
            0.48 * grid_score
            + 0.18 * on16
            + 0.14 * phase_fit
            + 0.10 * dur_fit
            + 0.10 * spec_support(cand)
            + audio_bonus
            - octave_pen
        ) * prior
        results.append((total, cand, err16, err8, phase_s))

    results.sort(key=lambda item: -item[0])
    # Refine winning tempo slightly via linear regression on quantized attack positions if steady.
    best_score, best_bpm, best_err16, _, best_phase = results[0]
    if best_err16 < 0.042 and len(g_times) >= 12:
        period = 60.0 / best_bpm
        pos = (g_times - best_phase) / period
        q_pos = np.round(pos * 4.0) / 4.0
        inliers = np.abs(pos - q_pos) <= 0.11
        if np.sum(inliers) >= max(8, int(0.65 * len(g_times))) and np.ptp(q_pos[inliers]) >= 4.0:
            slope, intercept = np.polyfit(q_pos[inliers], g_times[inliers], 1)
            if slope > 0:
                refined = 60.0 / slope
                if abs(refined - best_bpm) / best_bpm < 0.04:
                    best_bpm = float(refined)
    second_score = results[1][0] if len(results) > 1 else 0.0
    return {
        "qpm": round(float(best_bpm), 3),
        "err16": float(best_err16),
        "score": float(best_score),
        "second_score": float(second_score),
        "candidates": [round(float(b), 3) for _, b, _, _, _ in results[:5]],
    }


def _midi_harmonic_change(notes, beats, first, length):
    """Per-beat harmonic change strength from MIDI pitch classes via Tonnetz + cosine distance."""
    chroma = np.zeros((12, length), dtype=np.float64)
    for n in notes:
        if n["is_drum"]:
            continue
        s = float(beat_at(n["start_s"], beats))
        e = float(beat_at(n["end_s"], beats))
        lo = max(first, int(np.floor(s)))
        hi = min(first + length - 1, int(np.floor(max(s, e - 1e-6))))
        pc = round(n["pitch"]) % 12
        for b in range(lo, hi + 1):
            overlap = max(0.0, min(e, b + 1.0) - max(s, float(b)))
            if overlap > 0:
                chroma[pc, b - first] += overlap
    norms = np.linalg.norm(chroma, axis=0, keepdims=True)
    chroma_n = chroma / np.maximum(norms, 1e-8)
    tonnetz = TONNETZ_PHI @ chroma_n
    hc = np.zeros(length, dtype=np.float64)
    if length > 1:
        cos_dist = np.clip(1.0 - np.sum(chroma_n[:, 1:] * chroma_n[:, :-1], axis=0), 0.0, 1.0)
        ton_dist = np.linalg.norm(tonnetz[:, 1:] - tonnetz[:, :-1], axis=0)
        hc[1:] = 0.5 * cos_dist + 0.5 * np.clip(ton_dist / 1.5, 0.0, 1.0)
        hc[0] = float(np.mean(hc[1:]))
    return hc


def _score_meters_and_phases_midi(notes, collapsed, beats, period, profile, first):
    """Score candidate meters (4/4, 3/4, 6/8) and downbeat phases using structural + harmonic cues."""
    starts = np.array([float(beat_at(g["start_s"], beats)) for g in collapsed], dtype=np.float64)
    ends = np.array([float(beat_at(g["end_s"], beats)) for g in collapsed], dtype=np.float64)
    vels = np.array([g["velocity"] for g in collapsed], dtype=np.float64)
    n_groups = len(starts)
    total_beats = max(1.0, float(np.ceil(ends.max()) - np.floor(starts.min())))

    hc = _midi_harmonic_change(notes, beats, first, len(profile))
    p_norm = profile / max(float(profile.max()), 1e-9)
    hc_norm = hc / max(float(hc.max()), 1e-9)
    combined_profile = p_norm + 0.45 * hc_norm

    repeats = {
        "4/4": max(repeat_strength(profile, 4), repeat_strength(profile, 2)),
        "3/4": repeat_strength(profile, 3),
    }
    comb_repeats = {
        "4/4": max(repeat_strength(combined_profile, 4), repeat_strength(combined_profile, 2)),
        "3/4": repeat_strength(combined_profile, 3),
    }

    min_beat = int(np.floor(starts.min() + 0.14))
    max_beat = int(np.ceil(ends.max() - 0.14))

    def eval_bar(bar_q, phase_off):
        # Bar lines at first + phase_off + k * bar_q
        origin = first + phase_off
        k_lo = int(np.ceil((min_beat - origin) / bar_q))
        k_hi = int(np.floor((max_beat - origin) / bar_q))
        lines = origin + np.arange(k_lo, k_hi + 1, dtype=np.float64) * bar_q
        if len(lines) < 2:
            return {"score": 0.0, "cross": 1.0, "hit": 0.0, "prom": 0.0, "mid_score": 0.0}
        # Notes strictly crossing a candidate bar line (Lerdahl & Jackendoff metrical grouping).
        tol = 0.15
        crosses = np.any((starts[:, None] < lines[None, :] - tol) & (ends[:, None] > lines[None, :] + tol), axis=1)
        cross_rate = float(np.mean(crosses)) if n_groups else 1.0
        # Fraction of bar lines that have a note attack.
        hits = np.any(np.abs(starts[:, None] - lines[None, :]) <= tol, axis=0)
        hit_rate = float(np.mean(hits))
        # Downbeat prominence contrast (salience + harmonic change).
        if len(combined_profile) > phase_off:
            on_bar = float(combined_profile[phase_off::bar_q].mean())
            all_mean = float(combined_profile.mean())
            prom = (on_bar - all_mean) / max(float(np.std(combined_profile)), 0.15)
        else:
            prom = 0.0

        # For 3-quarter bars, measure 6/8 (compound duple at +1.5) vs 3/4 (simple triple at +1.0, +2.0).
        mid_score = 0.0
        if bar_q == 3:
            mids = lines[:-1] + 1.5
            q1 = lines[:-1] + 1.0
            q2 = lines[:-1] + 2.0
            def cross_rate_for(boundary):
                return float(np.mean(np.any((starts[:, None] < boundary[None, :] - tol) & (ends[:, None] > boundary[None, :] + tol), axis=1)))
            mid_cross = cross_rate_for(mids)
            q_cross = 0.5 * (cross_rate_for(q1) + cross_rate_for(q2))
            mid_hit = float(np.mean(np.any(np.abs(starts[:, None] - mids[None, :]) <= tol, axis=0)))
            q_hit = 0.5 * (
                float(np.mean(np.any(np.abs(starts[:, None] - q1[None, :]) <= tol, axis=0)))
                + float(np.mean(np.any(np.abs(starts[:, None] - q2[None, :]) <= tol, axis=0)))
            )
            # Velocity / attack weight specifically on 1.5 vs average of 1.0 and 2.0.
            w_mid = float(vels[np.any(np.abs(starts[:, None] - mids[None, :]) <= tol, axis=1)].sum())
            w_q1 = float(vels[np.any(np.abs(starts[:, None] - q1[None, :]) <= tol, axis=1)].sum())
            w_q2 = float(vels[np.any(np.abs(starts[:, None] - q2[None, :]) <= tol, axis=1)].sum())
            w_q = 0.5 * (w_q1 + w_q2)
            w_ratio = (w_mid - w_q) / max(w_mid + w_q, 1e-6)
            # Positive mid_score strongly favors 6/8; negative favors 3/4.
            mid_score = 0.45 * (q_cross - mid_cross) + 0.35 * (mid_hit - q_hit) + 0.20 * w_ratio

        # Combined structural + periodicity + prominence score.
        rep = comb_repeats["4/4" if bar_q == 4 else "3/4"]
        score = (
            0.38 * (1.0 - cross_rate)
            + 0.26 * hit_rate
            + 0.20 * np.clip(0.5 + 0.35 * prom, 0.0, 1.0)
            + 0.16 * np.clip(0.5 + 0.5 * rep, 0.0, 1.0)
        )
        return {
            "score": float(score),
            "cross": cross_rate,
            "hit": hit_rate,
            "prom": float(prom),
            "mid_score": float(mid_score),
        }

    # Evaluate all phases for 4/4 and 3-quarter bars (3/4 & 6/8).
    by_bar = {}
    for bar_q in (4, 3):
        phases = [eval_bar(bar_q, p) for p in range(bar_q)]
        best_p = max(range(bar_q), key=lambda p: phases[p]["score"])
        by_bar[bar_q] = (best_p, phases)

    best_p4, p4_list = by_bar[4]
    best_p3, p3_list = by_bar[3]
    s4 = p4_list[best_p4]["score"]
    s3_base = p3_list[best_p3]["score"]
    mid_sig = p3_list[best_p3]["mid_score"]

    # Bonus for 6/8 when compound midpoint boundary (+1.5) is strongly respected & accented.
    s68 = s3_base + (0.14 * mid_sig if mid_sig > 0 else 0.18 * mid_sig)
    s34 = s3_base + (0.10 * (-mid_sig) if mid_sig < 0 else -0.08 * mid_sig)
    if mid_sig > 0.12:
        s68 += 0.05  # strong compound duple structure (attacks at 1.5, zero crossings at 1.5)

    # Slight tie-break toward 4/4 when evidence is weak or very short.
    if total_beats < 8:
        s4 += 0.04

    return {
        "meter_scores": {"4/4": round(float(s4), 4), "3/4": round(float(s34), 4), "6/8": round(float(s68), 4)},
        "phase_scores": {
            4: [round(p["score"], 4) for p in p4_list],
            3: [round(p["score"], 4) for p in p3_list],
        },
        "best_phase": {4: best_p4, 3: best_p3},
        "repeats": repeats,
        "mid_sig": float(mid_sig),
        "combined_profile": combined_profile,
    }


def _detect_midi_swing(collapsed, beats, meter):
    """Detect eighth-note swing ratio from MIDI note attack phases."""
    if meter == "6/8" or len(collapsed) < 8:
        return {"ratio": 0.5, "detected": False, "confidence": 0.0}
    starts = np.array([float(beat_at(g["start_s"], beats)) for g in collapsed], dtype=np.float64)
    frac = starts % 1.0
    off = frac[(frac >= 0.40) & (frac <= 0.78)]
    if len(off) < 4:
        return {"ratio": 0.5, "detected": False, "confidence": 0.0}
    med = float(np.median(off))
    straight = int(np.sum((off >= 0.43) & (off <= 0.57)))
    swung = int(np.sum((off >= 0.59) & (off <= 0.74)))
    if 0.59 <= med <= 0.73 and swung >= max(4, int(1.6 * max(straight, 1))):
        conf = float(np.clip((swung / max(len(off), 1) - 0.45) * 1.8, 0.25, 0.95))
        return {"ratio": round(med, 4), "detected": True, "confidence": round(conf, 4)}
    return {"ratio": round(med, 4), "detected": False, "confidence": 0.0}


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


def _audio_note_weights(times, weights, audio_rhythm):
    """Enrich flat-velocity note weights with polyphony-normalized acoustic loudness from audio."""
    a_times = audio_rhythm.get("accent_times_s") or []
    a_strengths = audio_rhythm.get("accent_strengths") or []
    if len(a_times) < 4 or len(a_times) != len(a_strengths):
        return weights
    at = np.asarray(a_times, dtype=np.float64)
    av = np.asarray(a_strengths, dtype=np.float64)
    # Count simultaneous notes within ±45 ms so chord polyphony does not masquerade as an accent.
    poly = np.sum(np.abs(times[:, None] - times[None, :]) <= 0.045, axis=1).astype(np.float64)
    per_note = np.full(len(times), np.nan, dtype=np.float64)
    for idx, t in enumerate(times):
        pos = int(np.searchsorted(at, t))
        best_val = None
        for cand in (pos - 1, pos):
            if 0 <= cand < len(at) and abs(at[cand] - t) <= 0.065:
                v = float(av[cand])
                if best_val is None or v > best_val:
                    best_val = v
        if best_val is not None:
            per_note[idx] = best_val / (max(1.0, poly[idx]) ** 0.72)
    valid = np.isfinite(per_note)
    if int(np.sum(valid)) < max(4, int(0.4 * len(times))):
        return weights
    med = float(np.median(per_note[valid]))
    if med <= 1e-9:
        return weights
    norm = np.where(valid, np.clip(per_note / med, 0.4, 2.2), 1.0)
    return weights * norm


def infer_grid(notes, qpm=None, phase=None, meter=None, key=None, pickup=None, tempo="auto",
               taps=None, audio_rhythm=None):
    """Infer tempo, beats, meter, downbeats and key from MIDI notes and optional audio rhythm.

    ``pickup`` is in quarters. ``taps`` is ``(beat_times, index_of_downbeat_or_None)``.
    ``audio_rhythm`` is an optional dict from :func:`scoreflow.audio_rhythm.analyze_audio`.
    Manual arguments (``qpm``, ``phase``, ``meter``, ``key``, ``pickup``, ``taps``) always win.
    """
    times = np.array([n["start_s"] for n in notes], dtype=np.float64)
    raw_weights = np.array([max(1, n["velocity"]) * (1.6 if n["is_drum"] else 1.)
                            for n in notes], dtype=np.float64)
    flat_velocity = len({n["velocity"] for n in notes}) == 1
    has_audio = bool(audio_rhythm and audio_rhythm.get("qpm") and audio_rhythm.get("beat_times"))
    # When MIDI velocities are uniform, restore real dynamic accents from the audio waveform.
    weights = _audio_note_weights(times, raw_weights, audio_rhythm) if (has_audio and flat_velocity) else raw_weights
    collapsed = collapse_attacks(notes, weights=weights)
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

    tempo_eval = None
    if qpm is None and not accent and not taps and len(collapsed) >= 8:
        tempo_eval = _evaluate_tempo_pool(notes, collapsed, ranked_tempos, audio_rhythm if has_audio else None)
        if tempo_eval:
            base_period = 60.0 / bpm
            base_phase, _ = _best_steady_phase(
                np.array([g["start_s"] for g in collapsed]),
                np.array([g["velocity"] for g in collapsed]),
                base_period,
            )
            base_err = misfit((np.array([g["start_s"] for g in collapsed]) - base_phase) / base_period)
            cand_bpm = tempo_eval["qpm"]
            ratio = cand_bpm / max(bpm, 1e-9)
            is_octave = abs(ratio - 0.5) < 0.06 or abs(ratio - 2.0) < 0.10
            is_compound_rel = abs(ratio - 0.75) < 0.06 or abs(ratio - 4.0 / 3.0) < 0.08
            if (
                (has_audio and abs(cand_bpm - float(audio_rhythm["qpm"])) / float(audio_rhythm["qpm"]) < 0.04 and tempo_eval["err16"] <= base_err + 0.01)
                or (tempo_eval["err16"] < base_err - 0.008)
                or (is_octave and tempo_eval["err16"] <= base_err + 0.006 and abs(cand_bpm - bpm) > 10.0)
                or (is_compound_rel and tempo_eval["err16"] < base_err - 0.003)
            ):
                bpm = cand_bpm
                if bpm not in rivals:
                    rivals = [bpm, *[b for b in rivals if abs(b - bpm) > 1.5]][:5]

    period = 60.0 / bpm
    start = phase
    if start is None:
        if has_audio and abs(bpm - float(audio_rhythm["qpm"])) / max(bpm, 1.0) < 0.04:
            midi_start, _ = _best_steady_phase(times, weights * salience(notes, period), period)
            a_phase = float(audio_rhythm["phase_s"]) % period
            if a_phase > period * .9:
                a_phase -= period
            diff = abs(((a_phase - midi_start + 0.5 * period) % period) - 0.5 * period)
            start = a_phase if diff <= 0.15 * period else midi_start
        else:
            start, _ = _best_steady_phase(times, weights * salience(notes, period), period)

    beats, followed = np.array([start, start + period], dtype=np.float64), False
    audio_beats_used = False
    if taps:
        beats, followed = np.asarray(taps[0], dtype=np.float64), True
    elif not accent and tempo != "steady" and (qpm is None or tempo == "follow") and len(notes) >= 16:
        steady_misfit = misfit(beat_at(times, beats))
        best_path, best_misfit = None, steady_misfit
        local = rank_tempos(times, weights, window=8.)
        guess = 60.0 / (qpm or (local[0][0] if local else bpm))
        weight = salience(notes, guess) * (weights / np.maximum(raw_weights, 1e-9))
        midi_path = follow(times, weight, guess)
        if midi_path is not None:
            on, off = (sum(weight[np.abs((beat_at(times, midi_path) + half + .5) % 1 - .5) < .1])
                       for half in (0, .5))
            if off > on:
                midi_path = time_at(np.arange(-1, len(midi_path)) + .5, midi_path)
            counts, _ = beat_profile(beat_at(times, midi_path), weight)
            pair = [counts[i::2].mean() for i in (0, 1)] if len(counts) > 8 else [1, 1]
            if 60 / np.median(np.diff(midi_path)) > 140 and max(pair) > 1.5 * min(pair):
                lead = int(np.floor(beat_at(times.min(), midi_path) + .13)) + int(np.argmax(pair))
                midi_path = time_at(np.arange(lead % 2 - 2, len(midi_path) + 2, 2), midi_path)
            midi_loose = misfit(beat_at(times, midi_path))
            if tempo == "follow" or (midi_loose < .75 * steady_misfit and steady_misfit - midi_loose > .01):
                best_path, best_misfit = midi_path, midi_loose

        if has_audio and len(audio_rhythm["beat_times"]) >= 4:
            a_beats = np.asarray(audio_rhythm["beat_times"], dtype=np.float64)
            if np.min(np.diff(a_beats)) > 0.15:
                a_loose = misfit(beat_at(times, a_beats))
                a_followed = bool(audio_rhythm.get("tempo_followed"))
                if (tempo == "follow" and a_loose < best_misfit) or (
                    a_followed and a_loose < .78 * steady_misfit and steady_misfit - a_loose > .01
                    and a_loose <= best_misfit + 0.004
                ):
                    best_path, best_misfit = a_beats, a_loose
                    audio_beats_used = True

        if best_path is not None:
            beats, followed = best_path, True

    if followed:
        inside = beats[(beats >= times.min() - period) & (beats <= times.max() + period)]
        bpm = float(60.0 / np.mean(np.diff(inside if len(inside) > 1 else beats)))
        period = 60.0 / bpm

    positions = beat_at(times, beats)
    dyn_salience = salience(notes, period) * (weights / np.maximum(raw_weights, 1e-9))
    profile, first = beat_profile(positions, dyn_salience)
    midi_struct = _score_meters_and_phases_midi(notes, collapsed, beats, period, profile, first)
    repeats = midi_struct["repeats"]

    # Only fuse audio meter/downbeat scores when audio tempo agrees with the chosen beat grid.
    audio_tempo_aligned = (
        has_audio and abs(bpm - float(audio_rhythm["qpm"])) / max(bpm, 1.0) <= 0.05
    )
    fused_meter_scores = dict(midi_struct["meter_scores"])
    if audio_tempo_aligned and audio_rhythm.get("meter_scores"):
        a_m_conf = float(audio_rhythm.get("confidence", {}).get("meter", 0.5))
        a_weight = (0.55 if flat_velocity else 0.40) * max(0.25, a_m_conf)
        a_scores = audio_rhythm["meter_scores"]
        a_max = max(float(v) for v in a_scores.values()) if a_scores else 1.0
        m_max = max(float(v) for v in fused_meter_scores.values()) if fused_meter_scores else 1.0
        for m_name in ("4/4", "3/4", "6/8"):
            m_norm = fused_meter_scores.get(m_name, 0.0) / max(m_max, 1e-9)
            a_norm = float(a_scores.get(m_name, 0.0)) / max(a_max, 1e-9)
            fused_meter_scores[m_name] = round((1.0 - a_weight) * m_norm + a_weight * a_norm, 4)

    meter_given = meter is not None
    if meter is None:
        ranked_meters = sorted(fused_meter_scores.items(), key=lambda kv: -kv[1])
        top_m, top_ms = ranked_meters[0]
        margin_needed = 0.025 if audio_tempo_aligned else 0.04
        if top_m != "4/4" and top_ms > fused_meter_scores["4/4"] + margin_needed:
            meter = top_m
        elif repeats["3/4"] > repeats["4/4"] + .05:
            meter = "6/8" if midi_struct["mid_sig"] > 0.08 else "3/4"
        else:
            meter = "4/4"
        strong = lambda step: weights[np.abs(positions - step * np.round(positions / step)) < .1].sum()
        if meter == "3/4" and (strong(1.5) > strong(1) * 1.15 or midi_struct["mid_sig"] > 0.12):
            meter = "6/8"

    bar = {"2/4": 2, "4/4": 4}.get(meter, 3)

    # Beat zero is the first bar line. Everything before it is the pickup.
    phase_given = phase is not None
    downbeat_conf = 1.0 if (phase_given or (taps and taps[1] is not None) or pickup is not None) else 0.5
    if phase is not None:
        zero = int(np.round(beat_at(phase, beats)))
    elif taps and taps[1] is not None:
        zero = taps[1]
        while zero - bar >= positions.min() - .13:
            zero -= bar
    elif pickup is not None:
        zero = int(np.round(positions.min() + pickup))
    else:
        classes = np.array([profile[i::bar].mean() if len(profile) > i else 0.0 for i in range(bar)], dtype=np.float64)
        c_norm = classes / max(float(classes.max()), 1e-9)
        if bar in midi_struct["phase_scores"]:
            s_arr = np.asarray(midi_struct["phase_scores"][bar], dtype=np.float64)
            s_norm = s_arr / max(float(s_arr.max()), 1e-9)
            phase_comb = 0.55 * s_norm + 0.45 * c_norm
        else:
            phase_comb = c_norm

        if audio_tempo_aligned and audio_rhythm.get("downbeat_times"):
            a_db_conf = float(audio_rhythm.get("confidence", {}).get("downbeat", 0.5))
            a_db_beats = np.rint(beat_at(np.asarray(audio_rhythm["downbeat_times"]), beats)).astype(int)
            a_votes = np.zeros(bar, dtype=np.float64)
            for b_idx in a_db_beats:
                a_votes[(b_idx - first) % bar] += 1.0
            if a_votes.max() > 0:
                a_votes /= a_votes.max()
                a_w = (0.55 if flat_velocity else 0.35) * max(0.25, a_db_conf)
                phase_comb = (1.0 - a_w) * phase_comb + a_w * a_votes

        order_p = np.argsort(phase_comb)[::-1]
        down = int(order_p[0])
        top_p = float(phase_comb[order_p[0]])
        sec_p = float(phase_comb[order_p[1]]) if len(order_p) > 1 else 0.0
        if len(profile) < 2 * bar or (top_p < 1.06 * max(float(phase_comb[0]), 1e-9) and not audio_tempo_aligned):
            down = 0  # no clear evidence against starting on a bar line
            downbeat_conf = 0.40 if len(profile) >= bar else 0.25
        else:
            margin_p = (top_p - sec_p) / max(top_p, 1e-9)
            downbeat_conf = float(np.clip(0.40 + 0.60 * min(1.0, margin_p * 3.5), 0.25, 0.98))
        zero = first + down

    ranked = rank_keys(notes)
    # Keys that fit nearly as well, leaving out enharmonic twins of a better one.
    close, seen = [], set()
    for fit, name in ranked:
        sound = (KEYS[name] % 12, name.split()[1])
        if fit >= ranked[0][0] - .2 and sound not in seen:
            seen.add(sound)
            close.append(name)
    key_given = key is not None
    key = key or ranked[0][1]
    if key not in KEYS:
        raise ValueError("Use a key such as G major or D minor")

    # Calibrated confidence scores (0..1) across tempo, meter, downbeat, and key.
    final_misfit = misfit(positions)
    if qpm is not None or taps:
        tempo_conf = 1.0
    elif accent:
        tempo_conf = 0.95
    else:
        grid_c = float(np.clip(1.0 - final_misfit / 0.072, 0.10, 0.98))
        if has_audio:
            a_tc = float(audio_rhythm.get("confidence", {}).get("tempo", 0.5))
            agree = abs(bpm - float(audio_rhythm["qpm"])) / max(bpm, 1.0) < 0.04
            tempo_conf = float(np.clip(0.5 * grid_c + 0.5 * a_tc + (0.08 if agree else -0.10), 0.10, 0.99))
        else:
            tempo_conf = grid_c

    if meter_given:
        meter_conf = 1.0
    elif accent:
        meter_conf = 0.92
    else:
        ms_vals = sorted(fused_meter_scores.values(), reverse=True)
        m_margin = (ms_vals[0] - ms_vals[1]) / max(ms_vals[0], 1e-6) if len(ms_vals) > 1 else 0.0
        meter_conf = float(np.clip(0.30 + 0.70 * min(1.0, m_margin * 4.0), 0.15, 0.98))

    if key_given:
        key_conf = 1.0
    else:
        k_top = ranked[0][0]
        k_sec = ranked[1][0] if len(ranked) > 1 else 0.0
        key_conf = float(np.clip(0.30 + 0.45 * max(0.0, k_top) + 0.25 * min(1.0, max(0.0, k_top - k_sec) * 3.0), 0.15, 0.98))

    overall_conf = round(float(0.35 * tempo_conf + 0.25 * meter_conf + 0.25 * downbeat_conf + 0.15 * key_conf), 4)
    confidence = {
        "tempo": round(float(tempo_conf), 4),
        "meter": round(float(meter_conf), 4),
        "downbeat": round(float(downbeat_conf), 4),
        "key": round(float(key_conf), 4),
        "overall": overall_conf,
    }

    if taps:
        rhythm_source = "taps"
    elif qpm is not None and phase_given and meter_given:
        rhythm_source = "manual"
    elif has_audio:
        rhythm_source = "audio+midi"
    else:
        rhythm_source = "midi"

    midi_swing = _detect_midi_swing(collapsed, beats, meter)
    if has_audio and audio_rhythm.get("swing", {}).get("detected"):
        swing = dict(audio_rhythm["swing"])
    else:
        swing = midi_swing

    # Renumber so that beat zero is the first bar line.
    index = np.arange(min(0, zero), max(len(beats), zero + 2)) if followed else np.array([zero, zero + 1])
    return dict(
        accent_grid=bool(accent),
        flat_velocity=flat_velocity,
        qpm=float(bpm),
        phase_s=float(time_at(zero, beats)),
        meter=meter,
        key=key,
        fifths=KEYS[key],
        tempo_followed=followed,
        beat_times=[float(t) for t in time_at(index, beats)],
        first_beat=int(index[0] - zero),
        tempo_candidates=rivals,
        key_candidates=close[:4],
        tempo_rival=(ranked_tempos[1][1] / ranked_tempos[0][1] if len(ranked_tempos) > 1 else 0.),
        bar_repeats=repeats,
        meter_scores=fused_meter_scores,
        confidence=confidence,
        rhythm_source=rhythm_source,
        audio_beats_used=audio_beats_used,
        swing=swing,
    )
