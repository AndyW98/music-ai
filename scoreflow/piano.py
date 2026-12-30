"""Piano-specific analysis and notation modes: sustain pedal, arpeggios, and playable reductions.

Provides:
- Sustain pedal estimation separating key release vs sounding duration, synchronized with
  harmonic changes so pedal markings break cleanly on chord boundaries
- Chord vs arpeggio differentiation (tight rolled chords vs sequential arpeggiated cascades)
- Three piano notation modes: ``faithful``, ``balanced``, and ``simplified``
- Practical hand-span checks and playable chord voicing for simplified mode
"""

from __future__ import annotations

from collections import defaultdict
import statistics

from .notation import DIV


def classify_arpeggios(notes: list[dict], max_step_s: float = 0.16, min_step_s: float = 0.045) -> list[dict]:
    """Detect deliberate arpeggios / broken chords (monotonic pitch cascades > 45 ms per step).

    Tight simultaneous spreads (<= 45 ms) are chords; sequential monotonic cascades of 3+
    overlapping or harmonically sustained notes at 45-160 ms steps are classified as arpeggios.
    """
    pitched = sorted((n for n in notes if not n["is_drum"]), key=lambda n: (n["start_s"], n["pitch"]))
    if len(pitched) < 3:
        return []
    arpeggios = []
    i = 0
    while i < len(pitched) - 2:
        run = [pitched[i]]
        direction = 0
        j = i + 1
        while j < len(pitched):
            prev = run[-1]
            cur = pitched[j]
            dt = cur["start_s"] - prev["start_s"]
            dp = round(cur["pitch"]) - round(prev["pitch"])
            if not (min_step_s <= dt <= max_step_s) or dp == 0 or abs(dp) > 12:
                break
            step_dir = 1 if dp > 0 else -1
            if direction == 0:
                direction = step_dir
            elif step_dir != direction:
                break
            # Notes in a pedaled/broken arpeggio typically overlap or sustain into the next attack.
            if prev["end_s"] < cur["start_s"] - 0.04:
                break
            run.append(cur)
            j += 1
        if len(run) >= 3:
            arpeggios.append({
                "note_ids": [n["id"] for n in run],
                "start_s": run[0]["start_s"],
                "end_s": max(n["end_s"] for n in run),
                "direction": "up" if direction > 0 else "down",
                "span_semitones": int(max(n["pitch"] for n in run) - min(n["pitch"] for n in run)),
            })
            i = j
        else:
            i += 1
    return arpeggios


def estimate_sustain_pedal(
    staves: dict[int, list[dict]],
    chords: list[dict],
    bar_ticks: int,
) -> list[dict]:
    """Estimate piano sustain pedal spans from overlapping sustained harmony and bass resonance.

    Returns a list of pedal events ``{"start": tick, "end": tick, "change": bool}`` where
    ``change=True`` indicates a legato pedal lift-and-retake on a harmonic change.
    """
    all_events = [e for events in staves.values() for e in events]
    if len(all_events) < 4:
        return []
    left = sorted(staves.get(2, []), key=lambda e: (e["start"], e["pitch"]))
    if not left:
        left = sorted(all_events, key=lambda e: (e["start"], e["pitch"]))

    # Detect segments where notes overlap across multiple attacks with aligned release times
    # (classic sustain-pedal signature: staggered attacks, simultaneous damper release!).
    by_end = defaultdict(list)
    for e in all_events:
        by_end[e["end"]].append(e)

    raw_spans = []
    for end_tick, group in sorted(by_end.items()):
        distinct_starts = sorted({e["start"] for e in group})
        if len(distinct_starts) >= 3:
            span_start = distinct_starts[0]
            span_len = end_tick - span_start
            # Sustain pedal spans typically last at least half a bar and cover a wide span or bass+upper harmony.
            pitches = [e["pitch"] for e in group]
            if span_len >= max(DIV, bar_ticks // 2) and (max(pitches) - min(pitches) >= 10):
                raw_spans.append((span_start, end_tick))

    # Also detect long sustained bass pedal points accompanied by moving upper notes.
    for bass_ev in left:
        dur = bass_ev["end"] - bass_ev["start"]
        if dur < bar_ticks // 2 or bass_ev["pitch"] > 55:
            continue
        under = [
            e for e in all_events
            if e is not bass_ev and bass_ev["start"] < e["start"] < bass_ev["end"]
            and e["end"] >= bass_ev["end"] - 3
        ]
        if len({e["start"] for e in under}) >= 2:
            raw_spans.append((bass_ev["start"], bass_ev["end"]))

    if not raw_spans:
        return []

    # Merge overlapping candidate spans.
    raw_spans.sort()
    merged = [list(raw_spans[0])]
    for a, b in raw_spans[1:]:
        if a <= merged[-1][1] + 6:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])

    # Split pedal spans cleanly on chord changes to avoid blurring harmonies.
    change_ticks = sorted({c["start_tick"] for c in chords if c.get("confidence", 0.0) >= 0.45})
    pedal_events = []
    for a, b in merged:
        cuts = [t for t in change_ticks if a + DIV <= t <= b - DIV]
        points = [a, *cuts, b]
        for idx, (seg_a, seg_b) in enumerate(zip(points, points[1:])):
            if seg_b - seg_a < DIV // 2:
                continue
            pedal_events.append({
                "start": int(seg_a),
                "end": int(seg_b),
                "change": idx > 0,
            })
    return pedal_events


def apply_piano_mode(
    staves: dict[int, list[dict]],
    pedal_spans: list[dict],
    mode: str = "faithful",
    max_span: int = 14,
) -> dict:
    """Apply piano notation mode (``faithful``, ``balanced``, or ``simplified``) in-place.

    - ``faithful``: no changes to quantized events (exact sounding durations & voices).
    - ``balanced``: trims pedal-extended inner arpeggio/chord tails back to key-release /
      next-attack boundaries when covered by a sustain pedal span, improving sight-reading.
    - ``simplified``: trims inner overlapping voices to one voice per hand and enforces
      a practical hand span (<= ``max_span`` semitones, keeping melody + bass + inner chord tones).
    """
    if mode not in ("faithful", "balanced", "simplified"):
        raise ValueError(f"Unknown piano mode: {mode!r}")
    stats = {"mode": mode, "pedal_spans": len(pedal_spans), "pedal_trimmed": 0, "span_pruned": 0}
    if mode == "faithful":
        return stats

    def under_pedal(start: int, end: int) -> bool:
        return any(p["start"] <= start and end <= p["end"] + 6 for p in pedal_spans)

    for staff, events in staves.items():
        if not events:
            continue
        by_start = defaultdict(list)
        for e in events:
            by_start[e["start"]].append(e)
        ordered_starts = sorted(by_start)

        # Balanced & simplified: shorten pedal-sustained arpeggio tails to the next attack
        # in the same hand (keeping long bass anchor notes intact on staff 2).
        for idx, s in enumerate(ordered_starts[:-1]):
            nxt = ordered_starts[idx + 1]
            for e in by_start[s]:
                if e["end"] > nxt and under_pedal(e["start"], e["end"]):
                    # Keep lowest bass note on left hand sustained if it anchors the bar.
                    if staff == 2 and e["pitch"] == min(x["pitch"] for x in by_start[s]) and e["pitch"] < 55:
                        continue
                    e["sounding_end"] = e["end"]
                    e["end"] = nxt
                    stats["pedal_trimmed"] += 1

        if mode == "simplified":
            # Keep practical hand spans (<= max_span) at each chord onset.
            pruned_events = []
            for s in ordered_starts:
                chord = sorted(by_start[s], key=lambda ev: ev["pitch"])
                if len(chord) >= 2 and chord[-1]["pitch"] - chord[0]["pitch"] > max_span:
                    # Right hand prioritizes top melody; left hand prioritizes lowest bass.
                    anchor = chord[-1] if staff == 1 else chord[0]
                    kept = [e for e in chord if abs(e["pitch"] - anchor["pitch"]) <= max_span]
                    stats["span_pruned"] += len(chord) - len(kept)
                    chord = kept
                # Unify chord release to median end and assign single voice for clean sight-reading.
                end_med = int(statistics.median_high([e["end"] for e in chord]))
                for e in chord:
                    e["end"] = max(e["start"] + 3, end_med)
                    e["voice"] = 1
                pruned_events.extend(chord)
            # Prevent overlaps between consecutive chords in single-voice simplified mode.
            pruned_events.sort(key=lambda ev: (ev["start"], ev["pitch"]))
            by_s2 = defaultdict(list)
            for e in pruned_events:
                by_s2[e["start"]].append(e)
            s2_list = sorted(by_s2)
            for a, b in zip(s2_list, s2_list[1:]):
                for e in by_s2[a]:
                    if e["end"] > b:
                        e["end"] = b
            staves[staff] = pruned_events

    return stats
