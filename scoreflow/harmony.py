"""Computational music theory: local key/modulations, chord recognition, phrases, and ornaments.

Grounded in:
- Krumhansl & Kessler (1982) tonal hierarchy profiles
- Temperley (2001, 2007) Kostka-Payne probabilistic key-finding profiles
- Meredith (2006) PS13 local tonal context for enharmonic spelling

All harmonic analyses act strictly as confidence, spelling, and structural signals —
never deleting legitimate chromatic, dissonant, or unconventional notes.
"""

from __future__ import annotations

from collections import defaultdict
import math

import numpy as np

from .rhythm import KEYS

# Temperley (2007) Kostka-Payne scale-degree occurrence probabilities, blended with Krumhansl-Kessler.
_KK_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_KK_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
_KP_MAJOR = np.array([0.748, 0.060, 0.488, 0.082, 0.670, 0.460, 0.096, 0.715, 0.104, 0.366, 0.057, 0.400])
_KP_MINOR = np.array([0.712, 0.084, 0.474, 0.618, 0.049, 0.460, 0.105, 0.747, 0.404, 0.067, 0.133, 0.330])

def _zscore(v: np.ndarray) -> np.ndarray:
    return (v - v.mean()) / max(float(v.std()), 1e-9)

BLENDED_PROFILES = {
    "major": 0.5 * _zscore(_KK_MAJOR) + 0.5 * _zscore(_KP_MAJOR),
    "minor": 0.5 * _zscore(_KK_MINOR) + 0.5 * _zscore(_KP_MINOR),
}

# Canonical 24 keys (choosing conventional enharmonic spellings around the circle of fifths).
CANONICAL_KEYS = [
    "C major", "G major", "D major", "A major", "E major", "B major",
    "F# major", "Db major", "Ab major", "Eb major", "Bb major", "F major",
    "A minor", "E minor", "B minor", "F# minor", "C# minor", "G# minor",
    "Eb minor", "Bb minor", "F minor", "C minor", "G minor", "D minor",
]

# Chord quality templates: (intervals_set, suffix, musicxml_kind, complexity_penalty)
CHORD_TEMPLATES = [
    ((0, 4, 7), "", "major", 0.00),
    ((0, 3, 7), "m", "minor", 0.00),
    ((0, 4, 7, 10), "7", "dominant", 0.04),
    ((0, 4, 7, 11), "maj7", "major-seventh", 0.05),
    ((0, 3, 7, 10), "m7", "minor-seventh", 0.04),
    ((0, 3, 6), "dim", "diminished", 0.06),
    ((0, 3, 6, 10), "m7b5", "half-diminished", 0.08),
    ((0, 3, 6, 9), "dim7", "diminished-seventh", 0.08),
    ((0, 4, 8), "aug", "augmented", 0.09),
    ((0, 5, 7), "sus4", "suspended-fourth", 0.07),
    ((0, 2, 7), "sus2", "suspended-second", 0.08),
]

SHARP_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
FLAT_NAMES = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]


def key_tonic(key: str) -> tuple[int, str]:
    mode = key.split()[1]
    tonic = (KEYS[key] * 7 + (9 if mode == "minor" else 0)) % 12
    return tonic, mode


def key_scale_pcs(key: str) -> set[int]:
    tonic, mode = key_tonic(key)
    intervals = (0, 2, 4, 5, 7, 9, 11) if mode == "major" else (0, 2, 3, 5, 7, 8, 10, 11)
    return {(tonic + i) % 12 for i in intervals}


def fifths_distance(key_a: str, key_b: str) -> int:
    """Circle-of-fifths distance between two keys (relative major/minor distance = 1)."""
    fa, fb = KEYS[key_a], KEYS[key_b]
    raw = abs(fa - fb) % 12
    circ = min(raw, 12 - raw)
    mode_diff = int(key_a.split()[1] != key_b.split()[1])
    return circ + mode_diff


def _note_chroma_vector(events: list[dict], start_tick: int, end_tick: int) -> tuple[np.ndarray, int | None]:
    """Duration + bass-weighted 12-bin pitch-class vector and lowest sounding pitch class."""
    chroma = np.zeros(12, dtype=np.float64)
    low_pitch = None
    for e in events:
        if e["end"] <= start_tick or e["start"] >= end_tick:
            continue
        overlap = min(e["end"], end_tick) - max(e["start"], start_tick)
        if overlap <= 0:
            continue
        pitch = round(e["pitch"])
        pc = pitch % 12
        # Mildly emphasize bass notes and stronger dynamic attacks.
        bass_boost = 1.35 if pitch < 55 else 1.0
        chroma[pc] += overlap * bass_boost
        if low_pitch is None or pitch < low_pitch:
            low_pitch = pitch
    return chroma, (low_pitch % 12 if low_pitch is not None else None)


def score_key_vector(chroma: np.ndarray, key: str, bass_pc: int | None = None) -> float:
    """Correlation score of a 12-bin pitch-class vector against ``key``."""
    if float(np.std(chroma)) < 1e-9:
        return 0.0
    tonic, mode = key_tonic(key)
    prof = np.roll(BLENDED_PROFILES[mode], tonic)
    corr = float(np.corrcoef(chroma, prof)[0, 1])
    bass_bonus = 0.06 if (bass_pc is not None and bass_pc == tonic) else 0.0
    return corr + bass_bonus - abs(KEYS[key]) * 0.002


def detect_modulations(
    events: list[dict],
    bar_ticks: int,
    global_key: str,
    window_bars: int = 2,
) -> list[dict]:
    """Detect local key regions and modulations using Viterbi HMM over 2-bar blocks."""
    if not events or bar_ticks <= 0:
        return [{"start_tick": 0, "end_tick": max(bar_ticks, 1), "key": global_key,
                 "fifths": KEYS[global_key], "confidence": 1.0}]
    max_tick = max(e["end"] for e in events)
    step = max(bar_ticks, bar_ticks * window_bars)
    blocks = list(range(0, max_tick, step))
    if len(blocks) < 2:
        return [{"start_tick": 0, "end_tick": max_tick, "key": global_key,
                 "fifths": KEYS[global_key], "confidence": 1.0}]

    # Always include the global key in the state space.
    states = list(CANONICAL_KEYS)
    if global_key not in states:
        states.append(global_key)
    n_s = len(states)
    n_b = len(blocks)

    emissions = np.zeros((n_b, n_s), dtype=np.float64)
    block_has_notes = []
    for bi, start in enumerate(blocks):
        end = min(max_tick, start + step)
        chroma, bass_pc = _note_chroma_vector(events, start, end)
        active = float(chroma.sum()) > 1e-6
        block_has_notes.append(active)
        if not active:
            continue
        for si, kname in enumerate(states):
            emissions[bi, si] = score_key_vector(chroma, kname, bass_pc=bass_pc)
            if kname == global_key:
                emissions[bi, si] += 0.03  # mild anchor toward global key

    # Transition matrix: penalize key changes proportionally to circle-of-fifths distance
    # so brief chromaticism does not trigger spurious modulations.
    trans = np.zeros((n_s, n_s), dtype=np.float64)
    for i, ka in enumerate(states):
        for j, kb in enumerate(states):
            if i == j:
                trans[i, j] = 0.0
            else:
                d = fifths_distance(ka, kb)
                trans[i, j] = -(0.28 + 0.14 * d)

    dp = np.full((n_b, n_s), -np.inf, dtype=np.float64)
    back = np.zeros((n_b, n_s), dtype=np.int32)
    dp[0] = emissions[0]
    for bi in range(1, n_b):
        scores = dp[bi - 1][:, None] + trans
        best_prev = scores.argmax(axis=0)
        dp[bi] = scores[best_prev, np.arange(n_s)] + emissions[bi]
        back[bi] = best_prev

    path = [int(np.argmax(dp[-1]))]
    for bi in range(n_b - 1, 0, -1):
        path.append(int(back[bi, path[-1]]))
    path.reverse()

    # Merge contiguous blocks sharing the same key.
    regions = []
    for bi, si in enumerate(path):
        start = blocks[bi]
        end = min(max_tick, start + step)
        kname = states[si]
        row = emissions[bi]
        sorted_e = np.sort(row)[::-1]
        margin = float(sorted_e[0] - sorted_e[1]) if len(sorted_e) > 1 else 0.0
        conf = float(np.clip(0.40 + 0.60 * min(1.0, max(0.0, margin) * 4.0), 0.25, 0.98))
        if regions and regions[-1]["key"] == kname:
            regions[-1]["end_tick"] = end
            regions[-1]["confidence"] = round(0.5 * (regions[-1]["confidence"] + conf), 4)
        else:
            regions.append({
                "start_tick": start,
                "end_tick": end,
                "key": kname,
                "fifths": KEYS[kname],
                "confidence": round(conf, 4),
            })
    return regions


def _pc_name(pc: int, fifths: int) -> str:
    return (FLAT_NAMES if fifths < 0 else SHARP_NAMES)[pc % 12]


def _chord_symbol(root_pc: int, suffix: str, bass_pc: int | None, fifths: int) -> str:
    base = f"{_pc_name(root_pc, fifths)}{suffix}"
    if bass_pc is not None and bass_pc != root_pc:
        return f"{base}/{_pc_name(bass_pc, fifths)}"
    return base


def analyze_chords(
    events: list[dict],
    bar_ticks: int,
    key: str,
    local_keys: list[dict] | None = None,
    step_ticks: int | None = None,
) -> list[dict]:
    """Recognize chords and inversions over harmonic segments with Viterbi smoothing."""
    if not events or bar_ticks <= 0:
        return []
    max_tick = max(e["end"] for e in events)
    step = step_ticks or (bar_ticks // 2 if bar_ticks % 2 == 0 and bar_ticks >= 48 else bar_ticks)
    segments = list(range(0, max_tick, step))
    if not segments:
        return []

    # Candidate vocabulary: 12 roots × len(CHORD_TEMPLATES).
    vocab = [(root, intervals, suffix, kind, pen)
             for root in range(12)
             for intervals, suffix, kind, pen in CHORD_TEMPLATES]
    n_v = len(vocab)
    n_t = len(segments)

    def key_at(tick: int) -> str:
        if local_keys:
            for reg in local_keys:
                if reg["start_tick"] <= tick < reg["end_tick"]:
                    return reg["key"]
        return key

    emissions = np.full((n_t, n_v), -1.0, dtype=np.float64)
    basses: list[int | None] = []
    seg_keys: list[str] = []
    seg_chromas: list[np.ndarray] = []
    active_segs = []

    for ti, start in enumerate(segments):
        end = min(max_tick, start + step)
        chroma, bass_pc = _note_chroma_vector(events, start, end)
        basses.append(bass_pc)
        lkey = key_at(start)
        seg_keys.append(lkey)
        total = float(chroma.sum())
        if total <= 1e-6:
            active_segs.append(False)
            seg_chromas.append(np.zeros(12, dtype=np.float64))
            emissions[ti] = 0.0
            continue
        active_segs.append(True)
        chroma_n = chroma / total
        seg_chromas.append(chroma_n)
        scale_pcs = key_scale_pcs(lkey)

        for vi, (root, intervals, _, _, pen) in enumerate(vocab):
            chord_pcs = [(root + iv) % 12 for iv in intervals]
            in_chord = float(sum(chroma_n[pc] for pc in chord_pcs))
            out_chord = 1.0 - in_chord
            # Coverage: reward chords whose tones actually appear in the segment.
            present = sum(1 for pc in chord_pcs if chroma_n[pc] >= 0.08) / len(chord_pcs)
            diatonic = sum(1 for pc in chord_pcs if pc in scale_pcs) / len(chord_pcs)
            root_hit = 0.14 if chroma_n[root] >= 0.12 else -0.10
            bass_fit = 0.14 if (bass_pc == root) else (0.06 if (bass_pc in chord_pcs) else -0.05)
            emissions[ti, vi] = (
                0.55 * in_chord
                - 0.45 * out_chord
                + 0.25 * present
                + 0.14 * diatonic
                + root_hit
                + bass_fit
                - pen
            )

    # Functional transition bonus (stay same chord, fifth root motion V->I / ii->V, fourth IV->I).
    roots = np.array([v[0] for v in vocab], dtype=np.int32)
    root_diff = (roots[None, :] - roots[:, None]) % 12  # target - source
    trans = np.full((n_v, n_v), -0.16, dtype=np.float64)
    trans[root_diff == 5] = -0.06  # descending fifth (e.g. G -> C, D -> G)
    trans[root_diff == 7] = -0.09  # ascending fifth (e.g. C -> G)
    trans[root_diff == 2] = -0.10  # step up (e.g. IV -> V)
    np.fill_diagonal(trans, 0.0)

    dp = np.full((n_t, n_v), -np.inf, dtype=np.float64)
    back = np.zeros((n_t, n_v), dtype=np.int32)
    dp[0] = emissions[0]
    for ti in range(1, n_t):
        scores = dp[ti - 1][:, None] + trans
        prev = scores.argmax(axis=0)
        dp[ti] = scores[prev, np.arange(n_v)] + emissions[ti]
        back[ti] = prev

    path = [int(np.argmax(dp[-1]))]
    for ti in range(n_t - 1, 0, -1):
        path.append(int(back[ti, path[-1]]))
    path.reverse()

    chords = []
    for ti, vi in enumerate(path):
        if not active_segs[ti]:
            continue
        start = segments[ti]
        end = min(max_tick, start + step)
        root, intervals, suffix, kind, _ = vocab[vi]
        chord_pcs = [(root + iv) % 12 for iv in intervals]
        chord_tone_count = sum(1 for pc in chord_pcs if seg_chromas[ti][pc] >= 0.08)
        bass_pc = basses[ti]
        inv = chord_pcs.index(bass_pc) if (bass_pc in chord_pcs) else 0
        fifths = KEYS[seg_keys[ti]]
        symbol = _chord_symbol(root, suffix, bass_pc if inv > 0 else root, fifths)
        row = emissions[ti]
        best_score = float(row[vi])
        other_root_scores = row[roots != root]
        root_margin = best_score - float(other_root_scores.max()) if len(other_root_scores) else 0.0
        coverage = chord_tone_count / len(chord_pcs)
        conf = float(np.clip(0.30 + 0.40 * coverage + 0.30 * min(1.0, max(0.0, root_margin) * 2.5), 0.20, 0.98))
        # Merge adjacent identical chord symbols.
        if chords and chords[-1]["symbol"] == symbol and chords[-1]["end_tick"] == start:
            chords[-1]["end_tick"] = end
            chords[-1]["confidence"] = round(0.5 * (chords[-1]["confidence"] + conf), 4)
            chords[-1]["chord_tone_count"] = max(chords[-1]["chord_tone_count"], chord_tone_count)
        else:
            chords.append({
                "start_tick": start,
                "end_tick": end,
                "root_pc": root,
                "quality": kind,
                "suffix": suffix,
                "bass_pc": bass_pc if bass_pc is not None else root,
                "inversion": inv,
                "symbol": symbol,
                "chord_pcs": chord_pcs,
                "chord_tone_count": chord_tone_count,
                "confidence": round(conf, 4),
            })
    return chords


def score_harmonic_confidence(
    events: list[dict],
    chords: list[dict],
    local_keys: list[dict],
    global_key: str,
) -> dict:
    """Attach non-destructive harmonic confidence & role to each event without deleting notes."""
    if not events:
        return {"mean_confidence": 1.0, "chromatic_notes": 0, "outlier_candidates": 0}

    ordered = sorted(events, key=lambda e: (e["start"], e["pitch"]))
    by_voice = defaultdict(list)
    for e in ordered:
        by_voice[(e.get("staff", 1), e.get("voice", 1))].append(e)

    # Index neighbor pitches in each voice for step-wise resolution check (passing/neighbor tones).
    neighbor_step = {}
    for line in by_voice.values():
        for idx, e in enumerate(line):
            prev_step = idx > 0 and abs(e["pitch"] - line[idx - 1]["pitch"]) in (1, 2)
            next_step = idx + 1 < len(line) and abs(e["pitch"] - line[idx + 1]["pitch"]) in (1, 2)
            neighbor_step[id(e)] = prev_step or next_step

    def chord_at(tick: int):
        for c in chords:
            if c["start_tick"] <= tick < c["end_tick"]:
                return c
        return None

    def key_at(tick: int) -> str:
        for reg in local_keys:
            if reg["start_tick"] <= tick < reg["end_tick"]:
                return reg["key"]
        return global_key

    confs = []
    chromatic = 0
    outliers = 0
    for e in ordered:
        pc = round(e["pitch"]) % 12
        ch = chord_at(e["start"])
        scale = key_scale_pcs(key_at(e["start"]))
        if ch and pc in ch["chord_pcs"]:
            role, conf = "chord_tone", 0.96
        elif pc in scale:
            role, conf = "scale_tone", 0.88
        elif neighbor_step.get(id(e)):
            # Legitimate chromatic passing tone, neighbor, or appoggiatura!
            role, conf = "passing_or_neighbor", 0.78
            chromatic += 1
        else:
            # Isolated chromatic leap — keep the note, flag lower harmonic confidence for review.
            dur = e["end"] - e["start"]
            role = "chromatic_color"
            conf = 0.60 if dur >= 12 else 0.42
            chromatic += 1
            if conf < 0.50:
                outliers += 1
        e["harmonic_role"] = role
        e["harmonic_confidence"] = round(conf, 4)
        confs.append(conf)

    return {
        "mean_confidence": round(float(np.mean(confs)), 4),
        "chromatic_notes": chromatic,
        "outlier_candidates": outliers,
    }


def detect_ornaments(notes: list[dict], max_dur_s: float = 0.075, max_gap_s: float = 0.04) -> list[dict]:
    """Identify candidate grace notes (short step-wise attacks leading into a longer principal note)."""
    pitched = sorted((n for n in notes if not n["is_drum"]), key=lambda n: (n["start_s"], n["pitch"]))
    ornaments = []
    for idx, n in enumerate(pitched):
        dur = n["end_s"] - n["start_s"]
        if dur > max_dur_s or dur <= 0:
            continue
        p = round(n["pitch"])
        for nxt in pitched[idx + 1: idx + 8]:
            gap = nxt["start_s"] - n["start_s"]
            if gap > max_dur_s + max_gap_s:
                break
            if nxt.get("track", nxt.get("part")) != n.get("track", n.get("part")) or gap < 0.015:
                continue
            dp = abs(round(nxt["pitch"]) - p)
            nxt_dur = nxt["end_s"] - nxt["start_s"]
            if dp in (1, 2) and nxt_dur >= max(0.12, 2.0 * dur):
                ornaments.append({
                    "note_id": n["id"],
                    "principal_id": nxt["id"],
                    "kind": "grace_candidate",
                    "interval": round(nxt["pitch"]) - p,
                    "duration_s": round(dur, 4),
                })
                break
    return ornaments


def detect_phrases(events: list[dict], chords: list[dict], bar_ticks: int) -> list[dict]:
    """Detect musical phrase boundaries from rests >= 1 beat and cadential V->I resolutions."""
    if not events:
        return []
    ordered = sorted(events, key=lambda e: (e["start"], -e["pitch"]))
    # Build top-line (melodic) spans.
    by_start = defaultdict(list)
    for e in ordered:
        by_start[e["start"]].append(e)
    starts = sorted(by_start)
    boundaries = [starts[0]]
    min_phrase = max(bar_ticks, 48)

    for prev_s, cur_s in zip(starts, starts[1:]):
        prev_end = max(e["end"] for e in by_start[prev_s])
        rest_gap = cur_s - prev_end
        if rest_gap >= 24 and cur_s - boundaries[-1] >= min_phrase:
            boundaries.append(cur_s)

    # Also add authentic cadence boundaries (V -> I on a strong bar boundary).
    for c1, c2 in zip(chords, chords[1:]):
        if (c2["root_pc"] - c1["root_pc"]) % 12 == 5 and c2["start_tick"] % max(bar_ticks, 1) == 0:
            end_cadence = c2["end_tick"]
            if all(abs(end_cadence - b) >= min_phrase for b in boundaries):
                boundaries.append(end_cadence)

    boundaries = sorted(set(boundaries))
    max_end = max(e["end"] for e in ordered)
    phrases = []
    for a, b in zip(boundaries, [*boundaries[1:], max_end]):
        if b > a:
            phrases.append({"start_tick": int(a), "end_tick": int(b)})
    return phrases


def find_repeated_motifs(events: list[dict], length: int = 4) -> list[dict]:
    """Find repeated melodic pitch-interval motifs (length >= 4 notes) for spelling consistency."""
    by_line = defaultdict(list)
    for e in sorted(events, key=lambda ev: (ev["start"], -ev["pitch"])):
        key = (e.get("staff", 1), e.get("voice", 1))
        # Keep top note at each onset in the voice.
        if not by_line[key] or by_line[key][-1]["start"] != e["start"]:
            by_line[key].append(e)

    seen: dict[tuple[int, ...], list[list[dict]]] = defaultdict(list)
    for line in by_line.values():
        if len(line) < length:
            continue
        for i in range(len(line) - length + 1):
            window = line[i:i + length]
            intervals = tuple(window[k + 1]["pitch"] - window[k]["pitch"] for k in range(length - 1))
            # Skip trivial all-zero repeated single pitches.
            if any(iv != 0 for iv in intervals):
                seen[intervals].append(window)

    motifs = []
    for intervals, occurrences in seen.items():
        if len(occurrences) >= 2:
            # Keep non-overlapping occurrences.
            clean = []
            for occ in occurrences:
                if not clean or occ[0]["start"] >= clean[-1][-1]["end"]:
                    clean.append(occ)
            if len(clean) >= 2:
                motifs.append({
                    "intervals": list(intervals),
                    "count": len(clean),
                    "starts": [occ[0]["start"] for occ in clean],
                })
    motifs.sort(key=lambda m: -m["count"])
    return motifs[:12]


def analyze_harmony(
    parts: dict,
    notes: list[dict],
    rhythm: dict,
) -> dict:
    """Run full Phase 4 harmonic analysis across all staves/parts."""
    all_events = [
        e for staves in parts.values() for events in staves.values() for e in events
    ]
    bar_ticks = int(rhythm.get("bar_ticks") or 96)
    global_key = rhythm["key"]
    modulations = detect_modulations(all_events, bar_ticks, global_key)
    chords = analyze_chords(all_events, bar_ticks, global_key, local_keys=modulations)
    conf_summary = score_harmonic_confidence(all_events, chords, modulations, global_key)
    ornaments = detect_ornaments(notes)
    phrases = detect_phrases(all_events, chords, bar_ticks)
    motifs = find_repeated_motifs(all_events)
    return {
        "global_key": global_key,
        "modulations": modulations,
        "chords": chords,
        "harmonic_confidence": conf_summary,
        "ornaments": ornaments,
        "phrases": phrases,
        "motifs": motifs,
    }
