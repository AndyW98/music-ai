"""Readable scores from saved performances, checked by rereading the output."""

import csv
import json
from pathlib import Path
import xml.etree.ElementTree as ET

import pretty_midi
import pytest

import compare
from scoreflow.__main__ import main
from scoreflow.evaluate import evaluate

BEAT = .6  # seconds per quarter at 100 BPM


def note(start, end, pitch, **extra):
    """A performed note, placed in quarters at 100 BPM."""
    return dict(start_s=start * BEAT, end_s=end * BEAT, pitch=pitch, velocity=80,
                is_drum=False, track=0, part="Keys", **extra)


SCALE = [note(i, i + 1, p) for i, p in enumerate([60, 62, 64, 65, 67, 69, 71, 72])]
FIXED = ["--qpm", "100", "--phase-s", "0", "--meter", "4/4", "--key", "C major"]


@pytest.fixture
def score(tmp_path, capsys):
    """Save notes as a performance, score it and return the output folder."""
    def run(notes, *options):
        path = tmp_path / "performance.json"
        path.write_text(json.dumps({"notes": [dict(n, id=i) for i, n in enumerate(notes)]}))
        assert main(["score", str(path), *options]) == 0
        report = Path(capsys.readouterr().out.strip())
        assert report.name == "report.md" and report.is_file()
        return report.parent
    return run


def measures(folder):
    return list(ET.parse(folder / "score.musicxml").getroot().iter("measure"))


def voice_lengths(measure):
    totals = {}
    for item in measure.findall("note"):
        if item.find("chord") is None:
            voice = item.findtext("voice")
            totals[voice] = totals.get(voice, 0) + int(item.findtext("duration"))
    return totals


def event_rows(folder):
    with (folder / "events.csv").open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def settings(folder):
    return json.loads((folder / "score.json").read_text(encoding="utf-8"))


def test_midi_and_event_map_agree(score):
    folder = score(SCALE, *FIXED)
    result = evaluate(folder / "score.mid", folder / "events.csv")["pooled"]
    assert result["truth"] == result["predicted"] == 8
    assert result["onset_pitch_offset"]["f1"] == 1


def test_musicxml_rereads_with_same_notes(score):
    (part,), tempo = compare.musicxml_parts(score(SCALE, *FIXED) / "score.musicxml")
    assert [(n["start_q"], n["end_q"], n["pitch"]) for n in part["notes"]] == [
        (i, i + 1, n["pitch"]) for i, n in enumerate(SCALE)]
    assert tempo == [(0, 100)]


def test_every_performed_note_is_traced(score):
    drum = dict(note(1, 1.2, 36), is_drum=True, track=1, part="Kit")
    folder = score([*SCALE, drum], *FIXED)
    ids = sorted(int(i) for row in event_rows(folder) for i in row["ids"].split())
    assert ids == list(range(8))
    assert settings(folder)["rhythm"]["drums_excluded"] == 1
    assert "1 percussion" in (folder / "report.md").read_text(encoding="utf-8")


def test_unequal_releases_fill_separate_voices(score):
    folder = score([note(0, 4, 48), note(0, 1, 64), note(0, 1, 67), note(1, 4, 65)], *FIXED)
    (bar,) = measures(folder)
    assert voice_lengths(bar) == {"1": 96, "2": 96}
    assert len(bar.findall("note/chord")) == 1


def test_note_across_bar_is_tied(score):
    folder = score([note(0, 3, 60), note(3, 6, 62), note(6, 8, 64)], *FIXED)
    first, second = measures(folder)
    assert first.findall("note")[-1].find("tie").get("type") == "start"
    assert second.findall("note")[0].find("tie").get("type") == "stop"
    assert len(event_rows(folder)) == 3


@pytest.mark.parametrize("options", [["--pickup-q", "1"], []])
def test_pickup_bar(score, options):
    later = [dict(n, start_s=n["start_s"] + BEAT, end_s=n["end_s"] + BEAT) for n in SCALE]
    folder = score([note(0, 1, 67), *later], "--qpm", "100", "--phase-s", str(BEAT),
                   "--meter", "4/4", "--key", "C major", *options)
    bars = measures(folder)
    assert [(b.get("number"), sum(voice_lengths(b).values())) for b in bars] == [
        ("0", 24), ("1", 96), ("2", 96)]
    assert bars[0].get("implicit") == "yes"


def test_piano_layout_uses_two_staves(score):
    folder = score([*SCALE, note(0, 8, 43)], *FIXED, "--layout", "piano")
    assert {(int(r["pitch"]) >= 60, r["staff"]) for r in event_rows(folder)} == {
        (True, "1"), (False, "2")}
    assert [c.text for c in ET.parse(folder / "score.musicxml").iter("sign")] == ["G", "F"]
    assert all(set(voice_lengths(b).values()) == {96} for b in measures(folder))


def test_reduce_keeps_one_voice_per_hand(score):
    notes = [note(0, 4, 64), note(1, 2, 67), note(0, 4, 43)]
    assert len(voice_lengths(measures(score(notes, *FIXED, "--layout", "piano"))[0])) == 3
    reduced = score(notes, *FIXED, "--layout", "piano", "--reduce")
    assert len(voice_lengths(measures(reduced)[0])) == 2
    assert settings(reduced)["rhythm"]["reduced"] is True


def test_triplet_grid(score):
    folder = score([note(i / 3, (i + 1) / 3, 60) for i in range(12)], *FIXED, "--grid", "1/3")
    (bar,) = measures(folder)
    assert voice_lengths(bar) == {"1": 96}
    assert len(bar.findall("note/time-modification")) == 12


def test_inferred_rhythm_is_recorded(score):
    folder = score([note(i / 2, (i + 1) / 2, p) for i, p in enumerate([60, 64, 67, 72] * 16)])
    rhythm = settings(folder)["rhythm"]
    assert rhythm["qpm"] == pytest.approx(100, abs=.5)
    assert rhythm["qpm"] in rhythm["tempo_candidates"]
    report = (folder / "report.md").read_text(encoding="utf-8")
    assert "| Tempo | 99.98 BPM | Estimated |" in report


@pytest.mark.parametrize("options, warned", [([], True), (["--phase-s", "0"], False)])
def test_report_warns_when_bar_lines_are_estimated(score, options, warned):
    report = (score(SCALE, "--qpm", "100", *options) / "report.md").read_text(encoding="utf-8")
    assert ("Bar lines are estimated" in report) is warned


def test_given_rhythm_is_marked_as_given(score):
    report = (score(SCALE, *FIXED) / "report.md").read_text(encoding="utf-8")
    assert "| Tempo | 100 BPM | Given |" in report
    assert "| Key | C major | Given |" in report
    assert "| Grid | 1/2 quarter | Estimated |" in report


def test_new_folder_each_time_and_source_untouched(score, tmp_path):
    first = score(SCALE, *FIXED)
    saved = {p.name: p.read_bytes() for p in first.iterdir()}
    source = (tmp_path / "performance.json").read_bytes()
    second = score(SCALE, *FIXED)
    assert (first.name, second.name) == ("score-001", "score-002")
    assert {p.name: p.read_bytes() for p in first.iterdir()} == saved
    assert (tmp_path / "performance.json").read_bytes() == source


def test_output_option(score, tmp_path):
    assert score(SCALE, *FIXED, "--output", str(tmp_path / "new")).parent == tmp_path / "new"


def test_title(score):
    root = ET.parse(score(SCALE, *FIXED, "--title", "A & B") / "score.musicxml").getroot()
    assert root.findtext("work/work-title") == "A & B"


GOOD = {"notes": [dict(n, id=i) for i, n in enumerate(SCALE)]}


@pytest.mark.parametrize("data, options, message", [
    ([], [], "performance JSON"),
    ({"notes": [{"pitch": 60}]}, [], "performance JSON"),
    ({"notes": []}, [], "No pitched notes"),
    ({"notes": [dict(GOOD["notes"][0], is_drum=True)]}, [], "No pitched notes"),
    ({"notes": [dict(GOOD["notes"][0], end_s=0)]}, [], "Invalid note"),
    (GOOD, ["--key", "H major"], "key"),
    (GOOD, ["--qpm", "nan"], "QPM"),
    (GOOD, ["--pickup-q", "4"], "Pickup"),
    (GOOD, ["--pickup-q", "1/0"], "Pickup"),
    (GOOD, ["--phase-s", "0.6", "--pickup-q", "0"], "precedes the pickup"),
    (GOOD, ["--phase-s", "5"], "precedes the pickup"),
    (GOOD, ["--meter", "6/8", "--grid", "1/3"], "triplet"),
    (GOOD, ["--pickup-q", "1/3", "--grid", "1/3"], "whole quarters"),
])
def test_invalid_request_leaves_no_output(tmp_path, capsys, data, options, message):
    path = tmp_path / "performance.json"
    path.write_text(json.dumps(data))
    with pytest.raises(SystemExit) as error:
        main(["score", str(path), "--qpm", "100", "--meter", "4/4", *options])
    assert error.value.code == 2
    assert message in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == [path]


def test_score_midi_keeps_tempo_and_meter(score):
    midi = pretty_midi.PrettyMIDI(str(score(SCALE, *FIXED) / "score.mid"))
    assert midi.get_tempo_changes()[1][0] == pytest.approx(100, abs=.01)
    assert [(t.numerator, t.denominator) for t in midi.time_signature_changes] == [(4, 4)]


def triplet(beat, pitch=60):
    return [note(beat + i / 3, beat + (i + 1) / 3, pitch + i) for i in range(3)]


def sixteenths(beat, pitch=70):
    return [note(beat + i / 4, beat + (i + 1) / 4, pitch + i) for i in range(4)]


def written(folder):
    """(start, end) in quarters for each note after rereading the MusicXML."""
    parts, _ = compare.musicxml_parts(folder / "score.musicxml")
    return sorted((round(n["start_q"], 3), round(n["end_q"], 3))
                  for part in parts for n in part["notes"])


def test_auto_grid_mixes_triplets_and_sixteenths(score):
    notes = [*triplet(0), *sixteenths(1), note(2, 4, 60)]
    folder = score(notes, *FIXED)
    assert written(folder) == sorted((round(n["start_s"] / BEAT, 3), round(n["end_s"] / BEAT, 3))
                                     for n in notes)
    items = measures(folder)[0].findall("note")
    assert [bool(n.findall("time-modification")) for n in items] == [True] * 3 + [False] * 5
    assert [t.get("type") for t in measures(folder)[0].iter("tuplet")] == ["start", "stop"]
    assert settings(folder)["rhythm"]["triplet_beats"] == 1
    assert "triplets in 1 beat " in (folder / "report.md").read_text(encoding="utf-8")


def test_triplet_eighths_have_one_beam(score):
    bar = measures(score(triplet(0), *FIXED, "--grid", "1/3"))[0]
    assert [b.get("number") for b in bar.iter("beam")] == ["1", "1", "1"]


def test_auto_grid_keeps_loose_sixteenths(score):
    shift = [.03, -.03, .03, -.03]  # about 18 ms
    notes = [dict(n, start_s=max(0, n["start_s"] + s * BEAT))
             for beat in range(4) for n, s in zip(sixteenths(beat), shift)]
    folder = score(notes, *FIXED)
    assert settings(folder)["rhythm"]["triplet_beats"] == 0
    assert [a for a, _ in written(folder)] == [i / 4 for i in range(16)]


def test_long_and_short_triplet_joins_neighbouring_triplets(score):
    folder = score([*triplet(0), note(1, 5 / 3, 60), note(5 / 3, 2, 62), note(2, 4, 64)], *FIXED)
    assert written(folder)[3:5] == [(1, 1.667), (1.667, 2)]
    pair = measures(folder)[0].findall("note")[3:5]
    assert [n.findtext("type") for n in pair] == ["quarter", "eighth"]


def test_hands_choose_triplets_independently(score):
    left = [note(i / 2, (i + 1) / 2, 48) for i in range(8)]
    right = [n for beat in range(4) for n in triplet(beat)]
    folder = score([*left, *right], *FIXED, "--layout", "piano")
    modified = {n.findtext("staff") for n in measures(folder)[0].findall("note")
                if n.find("time-modification") is not None}
    assert modified == {"1"}
    assert len(written(folder)) == 20


@pytest.mark.parametrize("options", [[], ["--grid", "1/3"]])
def test_triplet_pickup_fills_whole_beat(score, options):
    notes = [note(1 / 3, 2 / 3, 60), note(2 / 3, 1, 62), *triplet(1), note(2, 5, 64)]
    folder = score(notes, "--qpm", "100", "--phase-s", str(BEAT), "--meter", "4/4", *options)
    assert set(voice_lengths(measures(folder)[0]).values()) == {24}
    assert written(folder)[0] == (.333, .667)


def test_explicit_triplet_grid_writes_whole_beats_plainly(score):
    bar = measures(score([note(0, 1, 60), note(1, 4, 62)], *FIXED, "--grid", "1/3"))[0]
    assert not list(bar.iter("time-modification"))


def spellings(folder):
    marks = {None: "", "1": "#", "2": "##", "-1": "b", "-2": "bb"}
    return [p.findtext("step") + marks[p.findtext("alter")] + p.findtext("octave")
            for p in ET.parse(folder / "score.musicxml").iter("pitch")]


@pytest.mark.parametrize("key, pitches, expected", [
    ("D minor", [62, 61, 62], ["D4", "C#4", "D4"]),
    ("D minor", [69, 71, 73, 74], ["A4", "B4", "C#5", "D5"]),
    ("G minor", [67, 66, 65, 63], ["G4", "F#4", "F4", "Eb4"]),
    ("C# minor", [61, 60, 61], ["C#4", "B#3", "C#4"]),
    ("C major", [60, 70, 69], ["C4", "Bb4", "A4"]),
    ("C major", [62, 63, 64], ["D4", "D#4", "E4"]),
    ("C major", [64, 63, 62], ["E4", "Eb4", "D4"]),
    ("F major", [65, 66, 67], ["F4", "F#4", "G4"]),
    ("Gb major", [66, 71, 65], ["Gb4", "Cb5", "F4"]),
])
def test_spelling_follows_key_and_motion(score, key, pitches, expected):
    notes = [note(i, i + 1, p) for i, p in enumerate(pitches)]
    assert spellings(score(notes, *FIXED[:-1], key)) == expected


def test_tied_note_keeps_its_spelling(score):
    folder = score([note(0, 3, 62), note(3, 5, 63), note(5, 8, 64)], *FIXED)
    assert [s for s in spellings(folder) if s[0] == "D"] == ["D4", "D#4", "D#4"]


def review(folder):
    items = settings(folder)["review"]
    report = (folder / "report.md").read_text(encoding="utf-8")
    assert all(item in report for item in items)
    return " ".join(items)


def test_report_offers_other_keys_when_the_estimate_is_close(score):
    arpeggio = [note(i / 2, (i + 1) / 2, p) for i, p in enumerate([60, 64, 67, 64] * 16)]
    folder = score(arpeggio, *FIXED[:-2])
    keys = settings(folder)["rhythm"]["key_candidates"]
    assert keys[0] == settings(folder)["rhythm"]["key"] and "C major" in keys
    assert "C major" in review(folder)


def test_given_key_is_not_questioned(score):
    assert "Key" not in review(score(SCALE, *FIXED))


def test_review_counts_attacks_moved_far(score):
    late = dict(SCALE[3], start_s=SCALE[3]["start_s"] + .1)  # 100 ms after the beat
    folder = score([*SCALE[:3], late, *SCALE[4:]], *FIXED, "--grid", "1")
    assert "1 attack moved more than 50 ms" in review(folder)


def test_review_flags_wide_stretch_for_one_hand(score):
    chord = [note(0, 4, p) for p in (36, 55, 72, 91)]  # each hand spans a twelfth
    assert "wider than a tenth" in review(score(chord, *FIXED, "--layout", "piano"))
    assert "wider than a tenth" not in review(score(chord, *FIXED))


def test_clear_performance_has_nothing_to_review(score):
    assert settings(score(SCALE, *FIXED))["review"] == []


def test_occasional_sixteenths_survive_an_eighth_grid(score):
    notes = [*SCALE, *[note(i + 8, i + 9, n["pitch"]) for i, n in enumerate(SCALE)],
             *[note(i / 2, (i + 1) / 2, 50) for i in range(32)], *sixteenths(16), note(17, 20, 60)]
    folder = score(notes, *FIXED)
    assert settings(folder)["rhythm"]["grid_q"] == .5
    assert settings(folder)["rhythm"]["moved_attacks"] == 0
    assert [a for a, _ in written(folder)][-5:] == [16, 16.25, 16.5, 16.75, 17]
    assert "sixteenths in 1 beat" in (folder / "report.md").read_text(encoding="utf-8")


def test_sixteenth_pickup_on_an_eighth_grid(score):
    notes = [note(3.75, 4, 59), *[note(4 + i / 2, 4.5 + i / 2, 60) for i in range(16)]]
    folder = score(notes, "--qpm", "100", "--phase-s", str(4 * BEAT), "--meter", "4/4")
    assert set(voice_lengths(measures(folder)[0]).values()) == {6}


def test_clipped_quarter_beside_sixteenths_stays_a_quarter(score):
    notes = [*[note(i, i + 1, 50) for i in range(20)], *sixteenths(20, 72), note(20, 20.86, 60),
             note(21, 24, 60)]
    folder = score(notes, *FIXED)
    assert (20, 21) in written(folder)
    assert (20.25, 20.5) in written(folder)


def test_dotted_eighth_into_sixteenth_is_kept(score):
    notes = [*[note(i, i + 1, 50) for i in range(20)], note(20, 20.78, 72), note(20.75, 21, 74)]
    assert written(score(notes, *FIXED))[-2:] == [(20, 20.75), (20.75, 21)]


def test_wide_part_gets_two_staves(score):
    wide = [note(i, i + 1, p) for i in range(8) for p in (40, 47, 67, 72)]
    folder = score(wide, *FIXED)
    assert measures(folder)[0].findtext("attributes/staves") == "2"
    assert [c.findtext("sign") for c in measures(folder)[0].iter("clef")] == ["G", "F"]
    assert {(int(r["pitch"]) < 60, r["staff"]) for r in event_rows(folder)} == {
        (True, "2"), (False, "1")}


def test_wide_part_does_not_change_other_parts(score):
    wide = [note(i, i + 1, p) for i in range(8) for p in (40, 47, 67, 72)]
    tune = [dict(n, track=1, part="Vocals") for n in SCALE]
    root = ET.parse(score([*wide, *tune], *FIXED) / "score.musicxml").getroot()
    assert [p.findtext("measure/attributes/staves") for p in root.findall("part")] == ["2", None]


def test_few_low_notes_keep_one_staff(score):
    folder = score([*SCALE, *[note(8 + i, 9 + i, 72) for i in range(8)], note(0, 1, 45)], *FIXED)
    assert measures(folder)[0].find("attributes/staves") is None


def test_a_staff_never_needs_more_than_four_voices(score):
    # MuseScore 4 refuses a file with a fifth voice on one staff.
    held = [note(i / 2, 4, 60 + 2 * i) for i in range(7)]
    folder = score(held, *FIXED)
    bar = measures(folder)[0]
    assert set(voice_lengths(bar)) == {"1", "2", "3", "4"}
    assert set(voice_lengths(bar).values()) == {96}
    assert {int(float(r["pitch"])) for r in event_rows(folder)} == {60 + 2 * i for i in range(7)}
    assert "3 notes end early" in (folder / "report.md").read_text()


def test_one_chord_with_many_releases_fits_four_voices(score):
    folder = score([note(0, 4 - i / 2, 60 + 2 * i) for i in range(7)], *FIXED)
    lengths = voice_lengths(measures(folder)[0])
    assert len(lengths) == 4 and set(lengths.values()) == {96}
    assert len(event_rows(folder)) == 7


def test_four_voices_are_left_alone(score):
    folder = score([note(i / 2, 4, 60 + 2 * i) for i in range(4)], *FIXED)
    assert [float(r["time_s"]) + float(r["duration_s"]) for r in event_rows(folder)] == [
        pytest.approx(4 * BEAT)] * 4
    assert "end early" not in (folder / "report.md").read_text()


# Hand-specified reference attacks and releases in quarters. Deliberately
# bypass the score writer for the truth side of the benchmark.
@pytest.mark.parametrize("case,performance,expected", [
    ("steady", SCALE, [(i, i+1, n["pitch"]) for i, n in enumerate(SCALE)]),
    ("reattack", [note(0, .12, 60), note(.125, .25, 60), note(.25, 1, 62)],
     [(0, .125, 60), (.125, .25, 60), (.25, 1, 62)]),
    ("chord", [note(0, .25, 60), note(.25, .5, 62), note(.59, 1, 64),
               note(.6, 1, 67), note(.65, 1, 71)],
     [(0, .25, 60), (.25, .5, 62), (.5, 1, 64), (.5, 1, 67), (.5, 1, 71)]),
    ("early_release", [note(0, .25, 60), note(.25, .5, 62), note(.5, 1, 64),
                       note(1, 1.85, 65), note(2, 3, 67)],
     [(0, .25, 60), (.25, .5, 62), (.5, 1, 64), (1, 2, 65), (2, 3, 67)]),
    ("intentional_rest", [note(0, .5, 60), note(1, 2, 62)], [(0, .5, 60), (1, 2, 62)]),
    ("triplets", triplet(0), [(i/3, (i+1)/3, 60+i) for i in range(3)]),
], ids=lambda v: v if isinstance(v, str) else None)
def test_quantizer_benchmark(score, case, performance, expected):
    from scoreflow.scorediff import exact_metrics, read_score

    truth = [dict(start=a, end=b, pitch=p) for a, b, p in expected]
    results = {}
    for mode in ("legacy", "context"):
        folder = score(performance, *FIXED, "--quantizer", mode)
        actual, _ = read_score(folder / "score.musicxml")
        results[mode] = exact_metrics(truth, actual, ("start", "pitch", "end"))["f1"]
    print(case, results)
    assert results["context"] == 1
    if case in ("reattack", "chord", "early_release"):
        assert results["legacy"] < 1


def test_explicit_grid_unchanged(score):
    notes = [note(0, .12, 60), note(.125, .25, 60), note(.25, 1, 62)]
    assert event_rows(score(notes, *FIXED, "--grid", "1/4")) == event_rows(
        score(notes, *FIXED, "--grid", "1/4", "--quantizer", "legacy"))


@pytest.mark.parametrize("durations,hooks", [
    ([.75, .25], ["backward hook"]), ([.25, .75], ["forward hook"]),
    ([.25, .5, .25], ["forward hook", "backward hook"])])
def test_secondary_beam_hooks(score, durations, hooks):
    notes = []
    start = 0
    for duration in durations:
        notes.append(note(start, start+duration, 60))
        start += duration
    bar = measures(score(notes, *FIXED, "--grid", "1/4"))[0]
    assert [b.text for b in bar.findall("note/beam[@number='2']")] == hooks


def test_compound_meter_shows_second_beat(score):
    folder = score([note(0, 2, 60), note(2, 3, 62)], *FIXED, "--meter", "6/8")
    bar = measures(folder)[0]
    assert [int(n.text) for n in bar.findall("note/duration")] == [36, 12, 24]
    assert [n.get("type") for n in bar.findall("note/tie")] == ["start", "stop"]
    assert written(folder) == [(0, 2), (2, 3)]


def test_pickup_beams_count_back_from_barline(score):
    notes = [note(i/2, (i+1)/2, 60) for i in range(3)]
    bar = measures(score(notes, *FIXED, "--phase-s", ".9", "--pickup-q", "1.5"))[0]
    assert [n.findtext("beam") for n in bar.findall("note")] == [None, "begin", "end"]


def test_three_beats_of_rest_show_half_bar(score):
    bar = measures(score([note(0, 1, 60)], *FIXED))[0]
    assert [n.findtext("type") for n in bar.findall("note") if n.find("rest") is not None] == [
        "quarter", "half"]


def test_short_release_on_sparse_beat(score):
    notes = [*sixteenths(0), note(1, 1.25, 60), note(2, 3, 62)]
    assert written(score(notes, *FIXED))[-2:] == [(1, 1.25), (2, 3)]


def test_uniform_dynamics_warn_when_meter_unknown(score):
    assert "same velocity" in review(score(SCALE))
    assert "same velocity" not in review(score(SCALE, *FIXED))
