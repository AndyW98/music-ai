"""MusicXML 4.0 and MIDI from a shared quantized event list, following professional engraving rules."""

from bisect import bisect_right
from collections import defaultdict
import csv
from itertools import accumulate
import statistics
import xml.etree.ElementTree as ET

import pretty_midi

from .notation import DIV
from .spelling import spell_events

BEAMS = {"eighth": 1, "16th": 2, "32nd": 3}
ACCIDENTAL_NAMES = {-2: "flat-flat", -1: "flat", 0: "natural", 1: "sharp", 2: "double-sharp"}
SHARP_ORDER = "FCGDAEB"
FLAT_ORDER = "BEADGCF"
STEP_PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
PC_ROOT_SHARP = [("C", 0), ("C", 1), ("D", 0), ("D", 1), ("E", 0), ("F", 0),
                 ("F", 1), ("G", 0), ("G", 1), ("A", 0), ("A", 1), ("B", 0)]
PC_ROOT_FLAT = [("C", 0), ("D", -1), ("D", 0), ("E", -1), ("E", 0), ("F", 0),
                ("G", -1), ("G", 0), ("A", -1), ("A", 0), ("B", -1), ("B", 0)]


def tag(parent, name, value=None, **attrs):
    node = ET.SubElement(parent, name, attrs)
    if value is not None:
        node.text = str(value)
    return node


def _key_alterations(fifths):
    """Map letter step ('A'..'G') to its key-signature alteration (-1, 0, +1)."""
    alts = {s: 0 for s in "ABCDEFG"}
    if fifths > 0:
        for s in SHARP_ORDER[:min(7, fifths)]:
            alts[s] = 1
    elif fifths < 0:
        for s in FLAT_ORDER[:min(7, -fifths)]:
            alts[s] = -1
    return alts


def _velocity_to_dynamic(vel):
    """Map MIDI velocity (1..127) to standard dynamic marking."""
    if vel < 36:
        return "pp"
    if vel < 54:
        return "p"
    if vel < 72:
        return "mp"
    if vel < 90:
        return "mf"
    if vel < 108:
        return "f"
    return "ff"


def _stem_direction(pitches, clef_sign, voice_rank, multi_voice):
    """Compute Gould (Behind Bars) stem direction: opposing in polyphony, farthest-from-middle in single voice."""
    if multi_voice:
        return "up" if voice_rank == 0 else "down"
    middle = 50 if clef_sign == "F" else 71  # D3 on bass staff, B4 on treble staff
    farthest = max(pitches, key=lambda p: (abs(p - middle), p))
    return "up" if farthest < middle else "down"


def split_span(start, end, beat, triplets, rest=False, bar_len=None):
    """Yield (start, duration, type, is_triplet). ``triplets`` holds beat numbers."""
    values = [(96, "whole"), (72, "half"), (48, "half"), (36, "quarter"), (24, "quarter"),
              (18, "eighth"), (12, "eighth"), (9, "16th"), (6, "16th"), (3, "32nd")]
    while start < end:
        limit = end - start
        inside = start // beat in triplets and (start % beat or limit < beat)
        if not inside and limit > beat and end % beat and end // beat in triplets:
            limit -= end % beat  # leave the triplet fragment for its own beat
        # Keep the second dotted-quarter pulse visible in compound duple
        # time, except for a single note lasting the entire measure.
        if beat == 36 and start == 0 and beat < end < 2 * beat:
            limit = beat
        if rest and beat == DIV and limit == 3 * beat:
            limit = beat if start % (2 * beat) else 2 * beat
        if start % beat:
            limit = min(limit, beat - start % beat)
        elif start % (beat * 2) and limit > beat and limit != 3 * beat:
            # Gould (Behind Bars, p. 166): in 3/4, a half note on beat 2 stays untied;
            # in 4/4, split across beat 3 to keep the middle of the bar visible.
            if not (not rest and bar_len == 3 * DIV and beat == DIV and start == DIV and limit == 2 * DIV):
                limit = beat
        for duration, kind in ([(16, "quarter"), (8, "eighth")] if inside else values):
            if duration <= limit:
                yield start, duration, kind, bool(inside)
                start += duration
                break
        else:
            raise ValueError("Unrepresentable duration on this grid")


def _beam_groups(pieces, beat, offset):
    """Map piece index to the list of indices sharing its primary beam group."""
    groups = {}
    i = 0
    while i < len(pieces):
        pos, _, kind, _, notes = pieces[i]
        if not notes or BEAMS.get(kind, 0) < 1:
            i += 1
            continue
        grp = [i]
        j = i + 1
        while j < len(pieces):
            p2, _, k2, _, n2 = pieces[j]
            if n2 and (p2 + offset) // beat == (pos + offset) // beat and BEAMS.get(k2, 0) >= 1:
                grp.append(j)
                j += 1
            else:
                break
        for idx in grp:
            groups[idx] = grp
        i = j
    return groups


def write_voice(measure, events, origin, length, staff, voice, beat, offset=0, *,
                clef_sign="G", voice_rank=0, multi_voice=False, key_alts=None,
                bar_alts=None, prev_bar_alts=None, bar_len=None):
    chords = defaultdict(list)
    for e in events:
        chords[max(0, e["start"] - origin), min(length, e["end"] - origin)].append(e)
    # Only triplet positions fall between 32nd-note steps.
    triplets = {(tick + offset) // beat for span in chords for tick in span if (tick + offset) % 3}
    cursor = 0
    spans = []
    for (start, end), group in sorted(chords.items()):
        if start < cursor:
            raise ValueError("Overlapping notes in a single voice")
        if start > cursor:
            spans.append((cursor, start, []))
        spans.append((start, end, sorted(group, key=lambda e: e["pitch"])))
        cursor = end
    if cursor < length:
        spans.append((cursor, length, []))
    if not chords:
        note = tag(measure, "note")
        tag(note, "rest", measure="yes")
        tag(note, "duration", length)
        tag(note, "voice", voice)
        tag(note, "staff", staff)
        return
    pieces = [(pos - offset, dur, kind, triplet, group) for a, b, group in spans
              for pos, dur, kind, triplet in split_span(a + offset, b + offset, beat, triplets, not group, bar_len=bar_len)]
    beam_map = _beam_groups(pieces, beat, offset)
    total = 0
    for i, (pos, dur, kind, triplet, group) in enumerate(pieces):
        total += dur
        # Unified stem direction for the beam group (or chord) per Elaine Gould's Behind Bars.
        stem_dir = None
        if group and kind != "whole":
            grp_indices = beam_map.get(i, [i])
            grp_pitches = [ev["pitch"] for idx in grp_indices for ev in pieces[idx][4]]
            stem_dir = _stem_direction(grp_pitches, clef_sign, voice_rank, multi_voice)
        for j, e in enumerate(group or [None]):
            note = tag(measure, "note")
            ties = []
            acc_tag = None
            cautionary = False
            if e:
                if j:
                    tag(note, "chord")
                pitch = tag(note, "pitch")
                step, alter, octave = e["name"]
                tag(pitch, "step", step)
                if alter:
                    tag(pitch, "alter", alter)
                tag(pitch, "octave", octave)
                is_tie_stop = e["start"] < origin + pos
                if is_tie_stop:
                    ties.append("stop")
                if e["end"] > origin + pos + dur:
                    ties.append("start")
                # MusicXML 4.0 explicit accidental & cautionary accidental tracking (Gould pp. 78-82).
                if key_alts is not None and bar_alts is not None and not is_tie_stop:
                    slot = (octave, step)
                    expected = bar_alts.get(slot, key_alts[step])
                    if alter != expected:
                        acc_tag = ACCIDENTAL_NAMES.get(alter)
                        bar_alts[slot] = alter
                    elif prev_bar_alts and slot in prev_bar_alts and prev_bar_alts[slot] != key_alts[step] and slot not in bar_alts:
                        # Cautionary accidental when returning to the key signature in the next measure.
                        acc_tag = ACCIDENTAL_NAMES.get(alter)
                        cautionary = True
                        bar_alts[slot] = alter
            else:
                tag(note, "rest")
            tag(note, "duration", dur)
            for t in ties:
                tag(note, "tie", type=t)
            tag(note, "voice", voice)
            tag(note, "type", kind)
            if dur in (72, 36, 18, 9):
                tag(note, "dot")
            if acc_tag:
                attrs = {"cautionary": "yes"} if cautionary else {}
                tag(note, "accidental", acc_tag, **attrs)
            if triplet:
                ratio = tag(note, "time-modification")
                tag(ratio, "actual-notes", 3)
                tag(ratio, "normal-notes", 2)
            if stem_dir:
                tag(note, "stem", stem_dir)
            tag(note, "staff", staff)
            beat_pos = (pos + offset) % beat
            if e and j == 0:
                for level in range(1, BEAMS.get(kind, 0) + 1):
                    def connected(index):
                        if not 0 <= index < len(pieces):
                            return False
                        p, _, other, _, notes = pieces[index]
                        return bool(notes and (p + offset) // beat == (pos + offset) // beat and BEAMS.get(other, 0) >= level)
                    left, right = connected(i - 1), connected(i + 1)
                    if level == 1:
                        before, after = left, right
                    if left or right:
                        tag(note, "beam", "continue" if left and right else
                            "end" if left else "begin", number=str(level))
                    elif level > 1 and (before or after):
                        # A lone short note within a primary beam needs a hook.
                        forward = after and (not before or beat_pos % (DIV // 2 ** (level - 1)) == 0)
                        tag(note, "beam", "forward hook" if forward else "backward hook",
                            number=str(level))
            bracket = ("start" if triplet and beat_pos == 0 else
                       "stop" if triplet and (beat_pos + dur) % beat == 0 else None)
            has_staccato = bool(e and j == 0 and e.get("staccato") and not ties)
            if ties or (bracket and not j) or has_staccato:
                marks = tag(note, "notations")
                for t in ties:
                    tag(marks, "tied", type=t)
                if bracket and not j:
                    tag(marks, "tuplet", type=bracket)
                if has_staccato:
                    tag(tag(marks, "articulations"), "staccato")
    if total != length:
        raise ValueError("Voice does not fill its measure")


def _plan_clef_changes(staves, lengths, staff_count):
    """Plan mid-piece clef changes when a grand-staff hand stays >= 2 ledger lines out of range for >= 2 bars."""
    clefs = {s: ("F" if s == 2 else "G") for s in range(1, staff_count + 1)}
    if staff_count == 1:
        ev1 = staves.get(1, [])
        clefs[1] = "F" if (ev1 and statistics.median(e["pitch"] for e in ev1) < 57) else "G"
        return clefs, {}

    # Compute pitch range per measure for each staff.
    bar_edges = list(accumulate(lengths, initial=0))
    changes = defaultdict(dict)  # bar_idx -> {staff: new_sign}
    for staff in (1, 2):
        events = staves.get(staff, [])
        if not events:
            continue
        bar_ranges = []
        for a, b in zip(bar_edges, bar_edges[1:]):
            ps = [e["pitch"] for e in events if e["end"] > a and e["start"] < b]
            bar_ranges.append((min(ps), max(ps)) if ps else None)
        cur = clefs[staff]
        for idx in range(1, len(lengths)):
            if bar_ranges[idx] is None:
                continue
            lo, hi = bar_ranges[idx]
            nxt = bar_ranges[idx + 1] if idx + 1 < len(lengths) else None
            if cur == "F" and lo >= 64 and nxt is not None and nxt[0] >= 64:
                cur = "G"
                changes[idx][staff] = "G"
            elif cur == "G" and staff == 2 and lo <= 58:
                cur = "F"
                changes[idx][staff] = "F"
            elif cur == "G" and staff == 1 and hi <= 55 and nxt is not None and nxt[1] <= 55:
                cur = "F"
                changes[idx][staff] = "F"
            elif cur == "F" and staff == 1 and hi >= 62:
                cur = "G"
                changes[idx][staff] = "G"
    return clefs, changes


def _emit_harmony(measure, chord, fifths):
    """Emit a MusicXML 4.0 <harmony> chord symbol element."""
    table = PC_ROOT_FLAT if fifths < 0 else PC_ROOT_SHARP
    r_step, r_alt = table[int(chord["root_pc"]) % 12]
    harm = tag(measure, "harmony")
    root = tag(harm, "root")
    tag(root, "root-step", r_step)
    if r_alt:
        tag(root, "root-alter", r_alt)
    tag(harm, "kind", chord.get("quality", "major"))
    if chord.get("inversion", 0) > 0 and chord.get("bass_pc") is not None:
        b_step, b_alt = table[int(chord["bass_pc"]) % 12]
        bass = tag(harm, "bass")
        tag(bass, "bass-step", b_step)
        if b_alt:
            tag(bass, "bass-alter", b_alt)


def write_score(folder, title, parts, lengths, rhythm, piano, harmony=None, show_chords=False):
    root = ET.Element("score-partwise", version="4.0")
    tag(tag(root, "work"), "work-title", title)
    tag(root, "movement-title", title)
    # Professional page, system, and staff spacing defaults (MusicXML 4.0).
    defaults = tag(root, "defaults")
    scaling = tag(defaults, "scaling")
    tag(scaling, "millimeters", "7.05556")
    tag(scaling, "tenths", "40")
    sys_layout = tag(defaults, "system-layout")
    tag(sys_layout, "system-distance", "110")
    tag(sys_layout, "top-system-distance", "70")
    staff_layout = tag(defaults, "staff-layout")
    tag(staff_layout, "staff-distance", "68")

    listing = tag(root, "part-list")
    top, bottom = map(int, rhythm["meter"].split("/"))
    qpm = rhythm["qpm"]
    speeds = rhythm["bar_qpm"]
    bar_ticks = list(accumulate(lengths, initial=0))
    bar_times = list(accumulate((n * 60 / (DIV * v) for n, v in zip(lengths, speeds)), initial=0.))

    def seconds(tick):
        i = min(bisect_right(bar_ticks, tick), len(lengths)) - 1
        return bar_times[i] + (tick - bar_ticks[i]) * 60 / (DIV * speeds[i])

    midi = pretty_midi.PrettyMIDI(initial_tempo=speeds[0], resolution=960)
    if rhythm["tempo_followed"]:
        # pretty_midi reads tempo changes from files but has no public way to add them.
        midi._tick_scales = [(tick * 960 // DIV, 60 / (v * 960)) for tick, v in zip(bar_ticks, speeds)]
        midi._update_tick_to_time(bar_ticks[-1] * 960 // DIV + 1)
    midi.time_signature_changes.append(pretty_midi.TimeSignature(top, bottom, 0))

    chords = (harmony or {}).get("chords") or []
    local_keys = (harmony or {}).get("modulations") or []
    pedal_spans = rhythm.get("pedal_spans") or []
    key_alts = _key_alterations(rhythm["fifths"])

    rows = []
    for index, (name, staves) in enumerate(parts.items(), 1):
        pid = f"P{index}"
        tag(tag(listing, "score-part", id=pid), "part-name", name)
        part = tag(root, "part", id=pid)
        staff_count = 2 if piano or any(staff == 2 for staff in staves) else 1
        inst = pretty_midi.Instrument(0, name=name)
        midi.instruments.append(inst)
        for events in staves.values():
            spell_events(events, rhythm["key"], chords=chords, local_keys=local_keys)

        initial_clefs, clef_changes = _plan_clef_changes(staves, lengths, staff_count)
        current_clefs = dict(initial_clefs)

        # Check whether velocity varies meaningfully across the part for expressive dynamics.
        all_vels = [e["velocity"] for events in staves.values() for e in events]
        emit_dynamics = len(lengths) >= 2 and all_vels and (max(all_vels) - min(all_vels) >= 20)
        last_dynamic = None
        prev_bar_alts = {s: {} for s in range(1, staff_count + 1)}

        origin = 0
        for bar, length in enumerate(lengths):
            number = bar if rhythm["pickup_q"] else bar + 1
            measure = tag(part, "measure", number=str(number))
            if not number:
                measure.set("implicit", "yes")
            # Clean 4-bar system breaks on longer scores (>= 8 bars) for readable page layout.
            if len(lengths) >= 8 and number > 1 and (number - 1) % 4 == 0:
                tag(measure, "print", **{"new-system": "yes"})
            if not bar:
                attrs = tag(measure, "attributes")
                tag(attrs, "divisions", DIV)
                key_el = tag(attrs, "key")
                tag(key_el, "fifths", rhythm["fifths"])
                tag(key_el, "mode", rhythm["key"].split()[1])
                time_el = tag(attrs, "time")
                tag(time_el, "beats", top)
                tag(time_el, "beat-type", bottom)
                if staff_count == 2:
                    tag(attrs, "staves", 2)
                for staff in range(1, staff_count + 1):
                    sign = initial_clefs[staff]
                    clef = tag(attrs, "clef", number=str(staff))
                    tag(clef, "sign", sign)
                    tag(clef, "line", 4 if sign == "F" else 2)
                if index == 1:
                    direction = tag(measure, "direction", placement="above")
                    mark = tag(tag(direction, "direction-type"), "metronome")
                    tag(mark, "beat-unit", "quarter")
                    tag(mark, "per-minute", round(qpm, 2))
                    tag(direction, "sound", tempo=str(speeds[0]))
            else:
                if bar in clef_changes:
                    attrs = tag(measure, "attributes")
                    for staff, sign in sorted(clef_changes[bar].items()):
                        current_clefs[staff] = sign
                        clef = tag(attrs, "clef", number=str(staff))
                        tag(clef, "sign", sign)
                        tag(clef, "line", 4 if sign == "F" else 2)
                if index == 1 and rhythm["tempo_followed"]:
                    # Blank words keep MuseScore from printing a tempo mark on every bar.
                    direction = tag(measure, "direction")
                    tag(tag(direction, "direction-type"), "words", " ")
                    tag(direction, "sound", tempo=f"{speeds[bar]:.4f}")

            # Optional chord symbols on part 1.
            if show_chords and index == 1 and chords:
                bar_chords = [c for c in chords if origin <= c["start_tick"] < origin + length]
                if bar_chords:
                    _emit_harmony(measure, bar_chords[0], rhythm["fifths"])

            # Expressive dynamic markings when dynamics vary across phrases.
            if emit_dynamics:
                bar_vels = [e["velocity"] for events in staves.values() for e in events
                            if origin <= e["start"] < origin + length]
                if bar_vels:
                    dyn = _velocity_to_dynamic(statistics.median(bar_vels))
                    if dyn != last_dynamic:
                        d_el = tag(measure, "direction", placement="below")
                        tag(tag(tag(d_el, "direction-type"), "dynamics"), dyn)
                        last_dynamic = dyn

            # Sustain pedal start/change/stop markings on grand-staff piano scores.
            if piano and staff_count == 2 and pedal_spans:
                for pspan in pedal_spans:
                    if origin <= pspan["start"] < origin + length:
                        p_dir = tag(measure, "direction", placement="below")
                        tag(tag(p_dir, "direction-type"), "pedal",
                            type="change" if pspan.get("change") else "start", line="yes")
                        tag(p_dir, "staff", 2)
                    if origin < pspan["end"] <= origin + length and not any(
                        other["start"] == pspan["end"] and other.get("change") for other in pedal_spans
                    ):
                        p_dir = tag(measure, "direction", placement="below")
                        tag(tag(p_dir, "direction-type"), "pedal", type="stop", line="yes")
                        tag(p_dir, "staff", 2)

            first = True
            for staff in range(1, staff_count + 1):
                groups = defaultdict(list)
                for e in staves.get(staff, []):
                    if e["end"] <= origin or e["start"] >= origin + length:
                        continue
                    voice = e["voice"] + (staff - 1) * 100
                    groups[voice].append(e)
                    if e["start"] >= origin:
                        a, b = (seconds(e[k]) for k in ("start", "end"))
                        inst.notes.append(pretty_midi.Note(e["velocity"], e["pitch"], a, b))
                        rows.append(dict(time_s=a, duration_s=b - a, pitch=e["pitch"], bar=number,
                                         beat=1 + (e["start"] - origin) * bottom / (4 * DIV), part=name,
                                         staff=staff, voice=voice, ids=" ".join(map(str, e["ids"]))))
                voice_items = sorted(groups.items()) or [(1 + (staff - 1) * 100, [])]
                multi_voice = len(voice_items) > 1
                bar_alts = {}
                for v_rank, (voice, notes) in enumerate(voice_items):
                    if not first:
                        tag(tag(measure, "backup"), "duration", length)
                    first = False
                    write_voice(
                        measure, notes, origin, length, staff, voice,
                        36 if rhythm["meter"] == "6/8" else DIV,
                        rhythm["bar_ticks"] - length if number == 0 else 0,
                        clef_sign=current_clefs[staff],
                        voice_rank=v_rank,
                        multi_voice=multi_voice,
                        key_alts=key_alts,
                        bar_alts=bar_alts,
                        prev_bar_alts=prev_bar_alts[staff],
                        bar_len=rhythm["bar_ticks"] if number > 0 else length,
                    )
                prev_bar_alts[staff] = bar_alts
            origin += length
    xml = folder / "score.musicxml"
    ET.ElementTree(root).write(xml, encoding="utf-8", xml_declaration=True)
    midi.write(str(folder / "score.mid"))
    with (folder / "events.csv").open("x", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, list(rows[0]))
        writer.writeheader()
        writer.writerows(sorted(rows, key=lambda r: r["time_s"]))
    return xml
