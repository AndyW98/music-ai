"""MusicXML and MIDI from a shared quantized event list."""

from bisect import bisect_right
from collections import defaultdict
import csv
from itertools import accumulate
import statistics
import xml.etree.ElementTree as ET

import pretty_midi

from .notation import DIV
from .spelling import spell_events


def tag(parent, name, value=None, **attrs):
    node = ET.SubElement(parent, name, attrs)
    if value is not None:
        node.text = str(value)
    return node


BEAMS = {"eighth": 1, "16th": 2, "32nd": 3}


def split_span(start, end, beat, triplets, rest=False):
    """Yield (start, duration, type, is_triplet). ``triplets`` holds beat numbers."""
    values = [(96,"whole"), (72,"half"), (48,"half"), (36,"quarter"), (24,"quarter"),
              (18,"eighth"), (12,"eighth"), (9,"16th"), (6,"16th"), (3,"32nd")]
    while start < end:
        limit = end - start
        inside = start//beat in triplets and (start % beat or limit < beat)
        if not inside and limit > beat and end % beat and end//beat in triplets:
            limit -= end % beat  # leave the triplet fragment for its own beat
        # Keep the second dotted-quarter pulse visible in compound duple
        # time, except for a single note lasting the entire measure.
        if beat == 36 and start == 0 and beat < end < 2 * beat:
            limit = beat
        if rest and beat == DIV and limit == 3 * beat:
            limit = beat if start % (2 * beat) else 2 * beat
        if start % beat:
            limit = min(limit, beat-start%beat)
        elif start % (beat*2) and limit > beat and limit != 3*beat:
            limit = beat
        for duration, kind in ([(16,"quarter"), (8,"eighth")] if inside else values):
            if duration <= limit:
                yield start, duration, kind, bool(inside)
                start += duration
                break
        else:
            raise ValueError("Unrepresentable duration on this grid")


def write_voice(measure, events, origin, length, staff, voice, beat, offset=0):
    chords = defaultdict(list)
    for e in events:
        chords[max(0, e["start"]-origin), min(length, e["end"]-origin)].append(e)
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
    pieces = [(pos - offset, dur, kind, triplet, group) for a,b,group in spans
              for pos,dur,kind,triplet in split_span(a + offset, b + offset, beat, triplets, not group)]
    total = 0
    for i, (pos, dur, kind, triplet, group) in enumerate(pieces):
        total += dur
        for j, e in enumerate(group or [None]):
            note = tag(measure, "note")
            ties = []
            if e:
                if j:
                    tag(note, "chord")
                pitch = tag(note, "pitch")
                step, alter, octave = e["name"]
                tag(pitch, "step", step)
                if alter:
                    tag(pitch, "alter", alter)
                tag(pitch, "octave", octave)
                if e["start"] < origin+pos:
                    ties.append("stop")
                if e["end"] > origin+pos+dur:
                    ties.append("start")
            else:
                tag(note, "rest")
            tag(note, "duration", dur)
            for t in ties:
                tag(note, "tie", type=t)
            tag(note, "voice", voice)
            tag(note, "type", kind)
            if dur in (72,36,18,9):
                tag(note, "dot")
            if triplet:
                ratio = tag(note, "time-modification")
                tag(ratio, "actual-notes", 3)
                tag(ratio, "normal-notes", 2)
            tag(note, "staff", staff)
            beat_pos = (pos + offset) % beat
            if e and j == 0:
                for level in range(1, BEAMS.get(kind, 0)+1):
                    def connected(index):
                        if not 0 <= index < len(pieces):
                            return False
                        p, _, other, _, notes = pieces[index]
                        return bool(notes and (p+offset)//beat == (pos+offset)//beat and BEAMS.get(other, 0) >= level)
                    left, right = connected(i-1), connected(i+1)
                    if level == 1:
                        before, after = left, right
                    if left or right:
                        tag(note, "beam", "continue" if left and right else
                            "end" if left else "begin", number=str(level))
                    elif level > 1 and (before or after):
                        # A lone short note within a primary beam needs a hook.
                        forward = after and (not before or beat_pos % (DIV // 2**(level-1)) == 0)
                        tag(note, "beam", "forward hook" if forward else "backward hook",
                            number=str(level))
            bracket = ("start" if triplet and beat_pos == 0 else
                       "stop" if triplet and (beat_pos+dur) % beat == 0 else None)
            if ties or (bracket and not j):
                marks = tag(note, "notations")
                for t in ties:
                    tag(marks, "tied", type=t)
                if bracket and not j:
                    tag(marks, "tuplet", type=bracket)
    if total != length:
        raise ValueError("Voice does not fill its measure")


def write_score(folder, title, parts, lengths, rhythm, piano):
    root = ET.Element("score-partwise", version="4.0")
    tag(tag(root, "work"), "work-title", title)
    tag(root, "movement-title", title)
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
    rows = []
    for index, (name, staves) in enumerate(parts.items(), 1):
        pid = f"P{index}"
        tag(tag(listing, "score-part", id=pid), "part-name", name)
        part = tag(root, "part", id=pid)
        staff_count = 2 if piano or any(staff == 2 for staff in staves) else 1
        inst = pretty_midi.Instrument(0, name=name)
        midi.instruments.append(inst)
        for events in staves.values():
            spell_events(events, rhythm["key"])
        origin = 0
        for bar, length in enumerate(lengths):
            number = bar if rhythm["pickup_q"] else bar+1
            measure = tag(part, "measure", number=str(number))
            if not number:
                measure.set("implicit", "yes")
            if not bar:
                attrs = tag(measure, "attributes")
                tag(attrs, "divisions", DIV)
                key = tag(attrs, "key")
                tag(key, "fifths", rhythm["fifths"])
                tag(key, "mode", rhythm["key"].split()[1])
                time = tag(attrs, "time")
                tag(time, "beats", top)
                tag(time, "beat-type", bottom)
                if staff_count == 2:
                    tag(attrs, "staves", 2)
                for staff in range(1,staff_count+1):
                    bass = staff == 2 or (staff_count == 1 and statistics.median(
                        e["pitch"] for e in staves[1]) < 57)
                    clef = tag(attrs, "clef", number=str(staff))
                    tag(clef, "sign", "F" if bass else "G")
                    tag(clef, "line", 4 if bass else 2)
                if index == 1:
                    direction = tag(measure, "direction", placement="above")
                    mark = tag(tag(direction, "direction-type"), "metronome")
                    tag(mark, "beat-unit", "quarter")
                    tag(mark, "per-minute", round(qpm, 2))
                    tag(direction, "sound", tempo=str(speeds[0]))
            elif index == 1 and rhythm["tempo_followed"]:
                # Blank words keep MuseScore from printing a tempo mark on every bar.
                direction = tag(measure, "direction")
                tag(tag(direction, "direction-type"), "words", " ")
                tag(direction, "sound", tempo=f"{speeds[bar]:.4f}")
            first = True
            for staff in range(1,staff_count+1):
                groups = defaultdict(list)
                for e in staves.get(staff, []):
                    if e["end"] <= origin or e["start"] >= origin+length:
                        continue
                    voice = e["voice"] + (staff-1)*100
                    groups[voice].append(e)
                    if e["start"] >= origin:
                        a, b = (seconds(e[k]) for k in ("start", "end"))
                        inst.notes.append(pretty_midi.Note(e["velocity"], e["pitch"], a, b))
                        rows.append(dict(time_s=a, duration_s=b-a, pitch=e["pitch"], bar=number,
                                         beat=1+(e["start"]-origin)*bottom/(4*DIV), part=name,
                                         staff=staff, voice=voice, ids=" ".join(map(str,e["ids"]))))
                for voice, notes in sorted(groups.items()) or [(1+(staff-1)*100, [])]:
                    if not first:
                        tag(tag(measure, "backup"), "duration", length)
                    first = False
                    write_voice(measure, notes, origin, length, staff, voice,
                                36 if rhythm["meter"] == "6/8" else DIV,
                                rhythm["bar_ticks"] - length if number == 0 else 0)
            origin += length
    xml = folder / "score.musicxml"
    ET.ElementTree(root).write(xml, encoding="utf-8", xml_declaration=True)
    midi.write(str(folder / "score.mid"))
    with (folder / "events.csv").open("x", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, list(rows[0]))
        writer.writeheader()
        writer.writerows(sorted(rows, key=lambda r: r["time_s"]))
    return xml
