"""Written scores compared with a correct score, note by note."""

import json
from pathlib import Path

import pytest

from scoreflow.__main__ import main
from scoreflow.scorediff import compare_scores

TYPES = {1: "quarter", 2: "half", 4: "whole", .5: "eighth"}


def write(path, bars, beats=4, fifths=0, before=""):
    """bars: lists of (name, octave, quarters, staff); name None is a rest."""
    text = [f"<score-partwise version='4.0'><part-list><score-part id='P1'><part-name>P"
            f"</part-name></score-part></part-list><part id='P1'>{before}"]
    for number, notes in enumerate(bars, 1):
        text.append(f"<measure number='{number}'>")
        if number == 1:
            text.append(f"<attributes><divisions>4</divisions><key><fifths>{fifths}</fifths></key>"
                        f"<time><beats>{beats}</beats><beat-type>4</beat-type></time></attributes>")
        for name, octave, length, staff in notes:
            alter = {"#": 1, "b": -1}.get(name[1:], 0) if name else 0
            head = (f"<pitch><step>{name[0]}</step><alter>{alter}</alter>"
                    f"<octave>{octave}</octave></pitch>" if name else "<rest/>")
            text.append(f"<note>{head}<duration>{round(length * 4)}</duration><voice>1</voice>"
                        f"<staff>{staff}</staff></note>")
        text.append("</measure>")
    path.write_text("".join(text) + "</part></score-partwise>", encoding="utf-8")
    return path


BARS = [[("C", 4, 1, 1), ("D", 4, 1, 1), ("Eb", 4, 1, 1), ("F", 4, 1, 1)],
        [("G", 4, 2, 1), ("C", 3, 2, 2)]]


@pytest.fixture
def truth(tmp_path):
    return write(tmp_path / "truth.musicxml", BARS)


def changed(tmp_path, bar, index, note, **options):
    bars = [list(b) for b in BARS]
    bars[bar][index] = note
    return write(tmp_path / "candidate.musicxml", bars, **options)


def test_identical_scores_need_no_edits(truth):
    result = compare_scores(truth, truth)
    assert result["attacks"]["f1"] == result["staff"] == result["spelling"] == 1
    assert result["lengths"] == result["bar_position"] == 1
    assert result["edits_per_100"] == 0 and result["note_values"] == 1


@pytest.mark.parametrize("bar, index, note, field", [
    (0, 2, ("D#", 4, 1, 1), "spelling"), (1, 1, ("C", 3, 2, 1), "staff"),
    (1, 1, ("C", 3, 1, 2), "lengths")])
def test_one_wrong_property_is_one_edit(tmp_path, truth, bar, index, note, field):
    result = compare_scores(truth, changed(tmp_path, bar, index, note))
    assert result["attacks"]["f1"] == 1
    assert {k for k in ("staff", "spelling", "lengths", "bar_position") if result[k] < 1} == {field}
    assert result["edits_per_100"] == pytest.approx(100 / 6)


def test_wrong_pitch_is_one_replacement(tmp_path, truth):
    result = compare_scores(truth, changed(tmp_path, 0, 0, ("B", 3, 1, 1)))
    assert result["attacks"]["recall"] == pytest.approx(5 / 6)
    assert result["edits_per_100"] == pytest.approx(100 / 6)


def test_doubled_note_values_are_recognised(tmp_path, truth):
    bars = [[(n, o, q * 2, s) for n, o, q, s in part]
            for part in (BARS[0][:2], BARS[0][2:], BARS[1][:1], BARS[1][1:])]
    result = compare_scores(truth, write(tmp_path / "slow.musicxml", bars))
    assert result["note_values"] == 2 and result["attacks"]["f1"] == 1
    assert result["strict"]["attacks"]["f1"] == pytest.approx(1/6)


def test_bar_lines_on_the_wrong_beat(tmp_path, truth):
    flat = [n for bar in BARS for n in bar]
    bars = [[(None, 0, 1, 1), *flat[:3]], [flat[3], flat[4], (flat[5][0], flat[5][1], 1, 2)]]
    result = compare_scores(truth, write(tmp_path / "late.musicxml", bars))
    assert result["attacks"]["f1"] == 1 and result["bar_position"] == 0


def test_silent_opening_bar_is_ignored(tmp_path, truth):
    before = ("<measure number='-1' implicit='yes'><attributes><divisions>4</divisions></attributes>"
              "<note print-object='no'><rest/><duration>4</duration></note></measure>")
    result = compare_scores(truth, write(tmp_path / "a.musicxml", BARS, before=before))
    assert result["bar_position"] == 1 and result["edits_per_100"] == 0


def test_tied_note_counts_once(tmp_path, truth):
    text = truth.read_text().replace(
        "<duration>8</duration><voice>1</voice><staff>1</staff></note>",
        "<duration>4</duration><tie type='start'/><voice>1</voice><staff>1</staff></note>"
        "<note><pitch><step>G</step><octave>4</octave></pitch><duration>4</duration>"
        "<tie type='stop'/><voice>1</voice><staff>1</staff></note>")
    path = tmp_path / "tied.musicxml"
    path.write_text(text)
    result = compare_scores(truth, path)
    assert result["edits_per_100"] == 0
    assert (result["written_symbols"], result["truth_symbols"]) == (7, 6)


def test_command_compares_several_scores(tmp_path, truth, capsys):
    other = changed(tmp_path, 0, 0, ("B", 3, 1, 1))
    assert main(["compare-scores", str(truth), str(other), "--truth", str(truth),
                 "--output", str(tmp_path / "out")]) == 0
    report = Path(capsys.readouterr().out.strip())
    assert "candidate.musicxml" in report.read_text(encoding="utf-8")
    rows = json.loads(report.with_suffix(".json").read_text())["scores"]
    assert [r["edits_per_100"] for r in rows] == [0, pytest.approx(100 / 6)]


@pytest.mark.parametrize("content", ["not xml", "<score-timewise/>", "<score-partwise/>"])
def test_unreadable_score(tmp_path, truth, capsys, content):
    path = tmp_path / "bad.musicxml"
    path.write_text(content)
    with pytest.raises(SystemExit) as exc:
        main(["compare-scores", str(path), "--truth", str(truth), "--output", str(tmp_path / "out")])
    assert exc.value.code == 2 and not (tmp_path / "out").exists()


def test_strict_retains_leading_rest(tmp_path, truth):
    bars = [[(None, 0, 1, 1), *BARS[0]], BARS[1]]
    result = compare_scores(truth, write(tmp_path / "shifted.musicxml", bars))
    assert result["attacks"]["f1"] == 1
    assert result["strict"]["attacks"]["f1"] == 0


def test_strict_preserves_duration_and_spelling_errors(tmp_path, truth):
    result = compare_scores(truth, changed(tmp_path, 1, 1, ("C", 3, 1, 2)))["strict"]
    assert result["attacks"]["f1"] == 1
    assert result["durations"]["f1"] == pytest.approx(5/6)
    result = compare_scores(truth, changed(tmp_path, 0, 2, ("D#", 4, 1, 1)))["strict"]
    assert result["durations"]["f1"] == 1
    assert result["written"]["f1"] == pytest.approx(5/6)
