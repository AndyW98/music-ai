"""Regression tests for Phase 4 (harmony & spelling), Phase 5 (piano), and Phase 6 (engraving)."""

import json
import xml.etree.ElementTree as ET

import pytest

from scoreflow import __main__ as cli
from scoreflow.export import write_score
from scoreflow.hands import split_hands
from scoreflow.harmony import (
    analyze_chords,
    analyze_harmony,
    detect_modulations,
    detect_ornaments,
    detect_phrases,
    find_repeated_motifs,
    score_harmonic_confidence,
)
from scoreflow.notation import DIV
from scoreflow.piano import apply_piano_mode, classify_arpeggios, estimate_sustain_pedal
from scoreflow.spelling import spell_events


def _note(nid, start_s, end_s, pitch, velocity=85, confidence=0.9):
    return {
        "id": nid,
        "track": 0,
        "start_s": float(start_s),
        "end_s": float(end_s),
        "pitch": int(pitch),
        "velocity": int(velocity),
        "confidence": float(confidence),
        "part": "Piano",
        "is_drum": False,
    }


def _event(start_q, dur_q, pitch, voice=1, velocity=85, ids=(1,)):
    return {
        "start": int(round(start_q * DIV)),
        "end": int(round((start_q + dur_q) * DIV)),
        "pitch": int(pitch),
        "voice": voice,
        "velocity": velocity,
        "ids": list(ids),
    }


def _run_score(tmp_path, notes, *extra_args):
    tmp_path.mkdir(parents=True, exist_ok=True)
    perf = tmp_path / "performance.json"
    perf.write_text(json.dumps({"notes": notes}), encoding="utf-8")
    out = tmp_path / "out"
    cli.main(["score", str(perf), "--output", str(out), *extra_args])
    folders = sorted(p for p in out.iterdir() if p.is_dir())
    assert folders
    return folders[-1]


# ---------------------------------------------------------------------------
# Phase 4: Music theory, harmonic intelligence, and chord-aware spelling
# ---------------------------------------------------------------------------


def test_detect_modulations_c_major_to_g_major():
    bar = 4 * DIV
    events = []
    # Bars 1-4: clear C major cadence (C - F - G - C)
    c_bars = [
        [48, 60, 64, 67],
        [53, 60, 65, 69],
        [55, 59, 62, 67],
        [48, 60, 64, 67],
    ]
    for b, chord in enumerate(c_bars):
        for p in chord:
            events.append({"start": b * bar, "end": (b + 1) * bar, "pitch": p, "voice": 1, "velocity": 85, "ids": [1]})
    # Bars 5-8: modulation to G major (G - C - D7 with F# - G)
    g_bars = [
        [43, 59, 62, 67],
        [48, 60, 64, 67],
        [50, 57, 62, 66],  # D major with F#
        [43, 59, 62, 67],
    ]
    for b, chord in enumerate(g_bars, start=4):
        for p in chord:
            events.append({"start": b * bar, "end": (b + 1) * bar, "pitch": p, "voice": 1, "velocity": 85, "ids": [1]})

    regions = detect_modulations(events, bar, "C major", window_bars=2)
    keys = [r["key"] for r in regions]
    assert keys[0] == "C major"
    assert "G major" in keys


def test_analyze_chords_and_inversions():
    bar = 4 * DIV
    events = []
    # Bar 1: C major root position (C3, E4, G4)
    for p in (48, 64, 67):
        events.append(_event(0, 4, p))
    # Bar 2: G major first inversion G/B (B2, D4, G4)
    for p in (47, 62, 67):
        events.append(_event(4, 4, p))
    # Bar 3: A minor root position (A2, C4, E4)
    for p in (45, 60, 64):
        events.append(_event(8, 4, p))
    # Bar 4: F major root position (F2, A3, C4)
    for p in (41, 57, 60):
        events.append(_event(12, 4, p))

    chords = analyze_chords(events, bar, "C major", step_ticks=bar)
    symbols = [c["symbol"] for c in chords]
    assert symbols[0] == "C"
    assert symbols[1].startswith("G") and "/B" in symbols[1]
    assert chords[1]["inversion"] == 1
    assert symbols[2] == "Am"
    assert symbols[3] == "F"


def test_chord_aware_enharmonic_spelling_secondary_dominant_and_borrowed():
    # In C major: E major triad (E, G#, B) should spell pitch 68 as G#4,
    # while Ab major triad (Ab, C, Eb) should spell 68 as Ab4 and 63 as Eb4.
    bar = 4 * DIV
    e_chord = [_event(0, 4, 64), _event(0, 4, 68), _event(0, 4, 71)]
    ab_chord = [_event(4, 4, 68), _event(4, 4, 72), _event(4, 4, 75)]
    events = e_chord + ab_chord
    chords = analyze_chords(events, bar, "C major", step_ticks=bar)
    spell_events(events, "C major", chords=chords)

    # E major third is G#4
    assert e_chord[1]["name"] == ("G", 1, 4)
    # Ab major root and fifth are Ab4 and Eb5
    assert ab_chord[0]["name"] == ("A", -1, 4)
    assert ab_chord[2]["name"] == ("E", -1, 5)


def test_harmonic_confidence_preserves_legitimate_chromatic_notes():
    bar = 4 * DIV
    # C major context with a deliberate chromatic passing tone F#4 -> G4
    events = [
        _event(0, 2, 48, ids=[1]),
        _event(0, 1, 65, ids=[2]),  # F4
        _event(1, 1, 66, ids=[3]),  # F#4 chromatic passing tone
        _event(2, 2, 67, ids=[4]),  # G4 resolution
        _event(2, 2, 48, ids=[5]),
    ]
    before_count = len(events)
    chords = analyze_chords(events, bar, "C major")
    summary = score_harmonic_confidence(events, chords, [], "C major")
    assert len(events) == before_count  # strictly non-destructive
    assert summary["chromatic_notes"] >= 1
    f_sharp = next(e for e in events if e["pitch"] == 66)
    assert 0.35 <= f_sharp["harmonic_confidence"] <= 1.0
    assert f_sharp["harmonic_role"] in ("passing_or_neighbor", "chord_tone", "diatonic")


def test_ornaments_phrases_and_motifs():
    # Two phrases separated by a rest, with a repeated 4-note motif and a quick grace note.
    notes = [
        _note(1, 0.00, 0.055, 61),  # grace note C#4 into D4
        _note(2, 0.06, 0.56, 62),
        _note(3, 0.56, 1.06, 64),
        _note(4, 1.06, 1.56, 65),
        _note(5, 1.56, 2.06, 67),
        # 1.2s phrase gap
        _note(6, 3.26, 3.76, 62),
        _note(7, 3.76, 4.26, 64),
        _note(8, 4.26, 4.76, 65),
        _note(9, 4.76, 5.26, 67),
    ]
    ornaments = detect_ornaments(notes)
    assert any(o["note_id"] == 1 and o["kind"] == "grace_candidate" for o in ornaments)

    events = [
        _event(0, 1, 62), _event(1, 1, 64), _event(2, 1, 65), _event(3, 1, 67),
        # 3-beat gap -> phrase boundary
        _event(7, 1, 62), _event(8, 1, 64), _event(9, 1, 65), _event(10, 1, 67),
    ]
    phrases = detect_phrases(events, [], 4 * DIV)
    assert len(phrases) == 2
    motifs = find_repeated_motifs(events)
    assert len(motifs) >= 1
    assert motifs[0]["count"] >= 2


# ---------------------------------------------------------------------------
# Phase 5: Piano pedal, arpeggios, hand crossing, and notation modes
# ---------------------------------------------------------------------------


def test_classify_arpeggios_vs_block_chord():
    # Block chord (10 ms spread) -> NOT an arpeggio
    chord_notes = [
        _note(1, 0.00, 1.0, 60),
        _note(2, 0.01, 1.0, 64),
        _note(3, 0.02, 1.0, 67),
    ]
    assert classify_arpeggios(chord_notes) == []

    # Ascending arpeggio (100 ms steps, overlapping) -> detected as arpeggio
    arp_notes = [
        _note(1, 0.0, 0.8, 48),
        _note(2, 0.1, 0.8, 52),
        _note(3, 0.2, 0.8, 55),
        _note(4, 0.3, 0.8, 60),
    ]
    arps = classify_arpeggios(arp_notes)
    assert len(arps) == 1
    assert arps[0]["direction"] == "up"
    assert arps[0]["span_semitones"] == 12


def test_sustain_pedal_estimation_and_piano_modes(tmp_path):
    # Pedaled C-major arpeggio bar followed by G-major arpeggio bar, all releasing at bar ends,
    # plus a wide 19-semitone right-hand chord to exercise simplified mode span pruning.
    notes = [
        # Bar 1 (C major, 0..2s at 120 BPM): staggered attacks, simultaneous release at 2.0s
        _note(1, 0.00, 2.00, 48),
        _note(2, 0.25, 2.00, 55),
        _note(3, 0.50, 2.00, 60),
        _note(4, 0.75, 2.00, 64),
        _note(5, 1.00, 2.00, 67),
        # Bar 2 (G major, 2..4s): staggered attacks, simultaneous release at 4.0s + wide RH chord
        _note(6, 2.00, 4.00, 43),
        _note(7, 2.25, 4.00, 50),
        _note(8, 2.50, 4.00, 59),
        _note(9, 2.50, 4.00, 79),  # wide span with B3/G5
        _note(10, 3.00, 4.00, 62),
    ]
    faithful = _run_score(tmp_path / "f", notes, "--layout", "piano", "--qpm", "120", "--meter", "4/4", "--phase-s", "0", "--key", "C major", "--piano-mode", "faithful", "--pedal")
    balanced = _run_score(tmp_path / "b", notes, "--layout", "piano", "--qpm", "120", "--meter", "4/4", "--phase-s", "0", "--key", "C major", "--piano-mode", "balanced", "--pedal")
    simplified = _run_score(tmp_path / "s", notes, "--layout", "piano", "--qpm", "120", "--meter", "4/4", "--phase-s", "0", "--key", "C major", "--piano-mode", "simplified")

    f_meta = json.loads((faithful / "score.json").read_text(encoding="utf-8"))
    b_meta = json.loads((balanced / "score.json").read_text(encoding="utf-8"))
    s_meta = json.loads((simplified / "score.json").read_text(encoding="utf-8"))

    assert f_meta["piano"]["pedal_spans"] >= 1
    assert b_meta["piano"]["pedal_trimmed"] >= 1
    assert s_meta["piano"]["mode"] == "simplified"
    # Verify <pedal> markings were emitted when --pedal is enabled
    root = ET.parse(faithful / "score.musicxml").getroot()
    assert len(list(root.iter("pedal"))) >= 2


def test_hand_crossing_continuity():
    # Continuous left-hand bass line rises briefly into middle register (C3-G3-C4-E4-G3)
    # while right hand stays high (C5-E5-G5); LH melody should stay in staff 2 cleanly.
    notes = [
        _note(1, 0.0, 0.5, 48), _note(2, 0.0, 0.5, 72),
        _note(3, 0.5, 1.0, 55), _note(4, 0.5, 1.0, 76),
        _note(5, 1.0, 1.5, 60), _note(6, 1.0, 1.5, 79),
        _note(7, 1.5, 2.0, 64), _note(8, 1.5, 2.0, 76),
        _note(9, 2.0, 2.5, 55), _note(10, 2.0, 2.5, 72),
    ]
    staves = split_hands(notes)
    assert staves == [2, 1, 2, 1, 2, 1, 2, 1, 2, 1]


# ---------------------------------------------------------------------------
# Phase 6: Professional engraving conventions (MusicXML 4.0)
# ---------------------------------------------------------------------------


def test_engraving_accidentals_stems_chords_dynamics_staccato_and_clefs(tmp_path):
    # 8 bars at 120 BPM (0.5s/beat):
    # - Varying velocities (piano pp in bars 1-4 -> forte ff in bars 5-8) for <dynamics>
    # - Chromatic note F#4 in bar 1 followed by F4 in bar 2 for cautionary natural <accidental>
    # - Short staccato note (80 ms) inside quarter-note context for <staccato/>
    # - 8 bars triggers 4-bar <print new-system="yes"/>
    # - --chords emits <harmony>
    notes = []
    nid = 1
    # Bars 1-4: soft C major with F#4 in bar 1 and F4 natural in bar 2
    bar1_pitches = [(0.0, 0.45, 60), (0.5, 0.45, 64), (1.0, 0.45, 66), (1.5, 0.08, 67)]  # last note staccato
    for s, dur, p in bar1_pitches:
        notes.append(_note(nid, s, s + dur, p, velocity=42)); nid += 1
    notes.append(_note(nid, 0.0, 2.0, 48, velocity=42)); nid += 1

    # Bar 2: F4 natural (cautionary natural after bar 1's F#4!)
    for i, p in enumerate((65, 64, 62, 60)):
        notes.append(_note(nid, 2.0 + i * 0.5, 2.45 + i * 0.5, p, velocity=42)); nid += 1
    notes.append(_note(nid, 2.0, 4.0, 48, velocity=42)); nid += 1

    # Bars 3-8: crescendo to loud forte in bars 5-8
    for bar_idx in range(2, 8):
        vel = 45 if bar_idx < 4 else 108
        t0 = bar_idx * 2.0
        for i, p in enumerate((60, 64, 67, 72)):
            notes.append(_note(nid, t0 + i * 0.5, t0 + i * 0.5 + 0.45, p, velocity=vel)); nid += 1
        # Left hand moves up high in bars 6-7 (>= E4) to test clef-change cleanliness or stays bass
        bass_p = 48 if bar_idx < 5 else 67
        notes.append(_note(nid, t0, t0 + 1.9, bass_p, velocity=vel)); nid += 1

    folder = _run_score(
        tmp_path, notes,
        "--qpm", "120", "--meter", "4/4", "--phase-s", "0", "--key", "C major", "--chords",
    )
    root = ET.parse(folder / "score.musicxml").getroot()

    # MusicXML 4.0 defaults layout
    assert root.find("defaults/scaling") is not None
    assert root.find("defaults/system-layout/system-distance") is not None

    # Explicit sharp in bar 1 and cautionary natural in bar 2
    accs = [a.text for a in root.iter("accidental")]
    assert "sharp" in accs
    assert "natural" in accs
    cautionary = [a for a in root.iter("accidental") if a.get("cautionary") == "yes"]
    assert len(cautionary) >= 1

    # Stems present on pitched notes
    stems = [s.text for s in root.iter("stem")]
    assert stems and set(stems) <= {"up", "down"}

    # Staccato articulation emitted for crisp short note
    assert len(list(root.iter("staccato"))) >= 1

    # Expressive dynamics emitted (pp/p and f/ff)
    dyns = list(root.iter("dynamics"))
    assert len(dyns) >= 2

    # Harmony chord symbols emitted when --chords is passed
    assert len(list(root.iter("harmony"))) >= 1

    # System break emitted at bar 5 for 8-bar score
    prints = [p for p in root.iter("print") if p.get("new-system") == "yes"]
    assert len(prints) >= 1


def test_three_four_beat_two_half_note_not_split(tmp_path):
    # Elaine Gould rule: in 3/4, a half note starting on beat 2 (beats 2-3) is standard
    # and must NOT be split into two tied quarter notes.
    notes = [
        _note(1, 0.0, 0.5, 60),  # beat 1 quarter
        _note(2, 0.5, 1.5, 64),  # beat 2 half note (beats 2-3)
    ]
    folder = _run_score(tmp_path, notes, "--qpm", "120", "--meter", "3/4", "--phase-s", "0", "--key", "C major")
    root = ET.parse(folder / "score.musicxml").getroot()
    e4_notes = [n for n in root.iter("note") if n.findtext("pitch/step") == "E"]
    assert len(e4_notes) == 1
    assert e4_notes[0].findtext("type") == "half"
    assert e4_notes[0].find("tie") is None
