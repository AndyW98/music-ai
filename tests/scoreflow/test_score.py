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
def test_report_warns_when_bar_lines_are_assumed(score, options, warned):
    report = (score(SCALE, "--qpm", "100", *options) / "report.md").read_text(encoding="utf-8")
    assert ("Bar lines are assumed" in report) is warned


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
