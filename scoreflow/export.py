"""MusicXML and MIDI from a shared quantized event list."""

from collections import Counter, defaultdict
import csv
import statistics
import xml.etree.ElementTree as ET

import pretty_midi

from .notation import DIV


def tag(parent, name, value=None, **attrs):
    node = ET.SubElement(parent, name, attrs)
    if value is not None:
        node.text = str(value)
    return node


def spell(pitch, fifths):
    names = ("C Db D Eb E F Gb G Ab A Bb B" if fifths < 0 else
             "C C# D D# E F F# G G# A A# B").split()
    name = names[pitch % 12]
    octave = pitch // 12 - 1
    if fifths >= 6 and name == "F":
        name = "E#"
    if fifths <= -6 and name == "B":
        name, octave = "Cb", octave + 1
    if fifths == 7 and name == "C":
        name, octave = "B#", octave - 1
    if fifths == -7 and name == "E":
        name = "Fb"
    return name[0], {"b": -1, "#": 1}.get(name[1:], 0), octave


def split_span(start, end, beat, triplet):
    values = [(96,"whole"), (72,"half"), (48,"half"), (36,"quarter"), (24,"quarter"),
              (18,"eighth"), (12,"eighth"), (9,"16th"), (6,"16th"), (3,"32nd")]
    if triplet:
        values = [(8, "eighth")]
    while start < end:
        limit = end - start
        if start % beat:
            limit = min(limit, beat-start%beat)
        elif start % (beat*2) and limit > beat and limit != 3*beat:
            limit = beat
        for duration, kind in values:
            if duration <= limit:
                yield start, duration, kind
                start += duration
                break
        else:
            raise ValueError("Unrepresentable duration on this grid")


def write_voice(measure, events, origin, length, staff, voice, beat, triplet, fifths):
    chords = defaultdict(list)
    for e in events:
        chords[max(0, e["start"]-origin), min(length, e["end"]-origin)].append(e)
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
    pieces = [(pos, dur, kind, group) for a,b,group in spans
              for pos,dur,kind in split_span(a,b,beat,triplet)]
    total = 0
    for i, (pos, dur, kind, group) in enumerate(pieces):
        total += dur
        for j, e in enumerate(group or [None]):
            note = tag(measure, "note")
            ties = []
            if e:
                if j:
                    tag(note, "chord")
                pitch = tag(note, "pitch")
                step, alter, octave = spell(e["pitch"], fifths)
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
            if e and j == 0:
                for level, threshold in enumerate((18,9,3), 1):
                    if dur > threshold:
                        continue
                    def connected(index):
                        if not 0 <= index < len(pieces):
                            return False
                        p, size, _, notes = pieces[index]
                        return notes and p//beat == pos//beat and size <= threshold
                    left, right = connected(i-1), connected(i+1)
                    if left or right:
                        tag(note, "beam", "continue" if left and right else
                            "end" if left else "begin", number=str(level))
            if ties or (triplet and not j):
                marks = tag(note, "notations")
                for t in ties:
                    tag(marks, "tied", type=t)
                if triplet and not j and pos % DIV in (0, 16):
                    tag(marks, "tuplet", type="start" if pos%DIV == 0 else "stop")
    if total != length:
        raise ValueError("Voice does not fill its measure")


def write_score(folder, title, parts, lengths, rhythm, piano):
    root = ET.Element("score-partwise", version="4.0")
    tag(tag(root, "work"), "work-title", title)
    tag(root, "movement-title", title)
    listing = tag(root, "part-list")
    top, bottom = map(int, rhythm["meter"].split("/"))
    qpm = rhythm["qpm"]
    midi = pretty_midi.PrettyMIDI(initial_tempo=qpm, resolution=960)
    midi.time_signature_changes.append(pretty_midi.TimeSignature(top, bottom, 0))
    rows = []
    for index, (name, staves) in enumerate(parts.items(), 1):
        pid = f"P{index}"
        tag(tag(listing, "score-part", id=pid), "part-name", name)
        part = tag(root, "part", id=pid)
        staff_count = 2 if piano else 1
        inst = pretty_midi.Instrument(0, name=name)
        midi.instruments.append(inst)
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
                if piano:
                    tag(attrs, "staves", 2)
                for staff in range(1,staff_count+1):
                    bass = staff == 2 or (not piano and statistics.median(
                        e["pitch"] for e in staves[1]) < 57)
                    clef = tag(attrs, "clef", number=str(staff))
                    tag(clef, "sign", "F" if bass else "G")
                    tag(clef, "line", 4 if bass else 2)
                if index == 1:
                    direction = tag(measure, "direction", placement="above")
                    mark = tag(tag(direction, "direction-type"), "metronome")
                    tag(mark, "beat-unit", "quarter")
                    tag(mark, "per-minute", round(qpm, 2))
                    tag(direction, "sound", tempo=str(qpm))
            first = True
            for staff in range(1,staff_count+1):
                groups = defaultdict(list)
                for e in staves.get(staff, []):
                    if e["end"] <= origin or e["start"] >= origin+length:
                        continue
                    voice = e["voice"] + (staff-1)*100
                    groups[voice].append(e)
                    if e["start"] >= origin:
                        a, b = (e[k]*60/(DIV*qpm) for k in ("start", "end"))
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
                                rhythm["grid_q"] == 1/3, rhythm["fifths"])
            origin += length
    xml = folder / "score.musicxml"
    ET.ElementTree(root).write(xml, encoding="utf-8", xml_declaration=True)
    midi.write(str(folder / "score.mid"))
    with (folder / "events.csv").open("x", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, list(rows[0]))
        writer.writeheader()
        writer.writerows(sorted(rows, key=lambda r: r["time_s"]))
    return xml
