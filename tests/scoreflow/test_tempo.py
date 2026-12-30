"""Following tempo changes, finding bar lines and splitting hands."""

import csv
import json
import math
from pathlib import Path
import xml.etree.ElementTree as ET

import numpy as np
import pretty_midi
import pytest

import compare
from scoreflow.__main__ import main
from scoreflow.beats import beat_at, time_at

LINE = [60, 64, 67, 72, 71, 67, 65, 62]


def drifting(beat):
    """Seconds of a beat when the tempo swings about 12% around 100 BPM."""
    return .5 + .6 * (beat + .12 * 16 / math.pi / 2 * (1 - math.cos(math.pi * beat / 8)))


def slowing(beat):
    """From 120 down to about 85 BPM over 64 beats."""
    return .5 + .5 * beat + .0016 * beat ** 2


def steady(beat):
    return .5 + .6 * beat


def play(clock, notes):
    """notes: (start beat, end beat, pitch)."""
    return [dict(id=i, track=0, part="Keys", is_drum=False, start_s=clock(a),
                 end_s=clock(b) - .01, pitch=p, velocity=80) for i, (a, b, p) in enumerate(notes)]


def melody(bars=16, beats=4):
    """Eighths over a long bass note on every downbeat."""
    notes = [(i / 2, (i + 1) / 2, LINE[i % 8]) for i in range(bars * beats * 2)]
    return notes + [(b * beats, (b + 1) * beats, 40 + b % 3) for b in range(bars)]


@pytest.fixture
def score(tmp_path, capsys):
    def run(performance, *options):
        path = tmp_path / "performance.json"
        path.write_text(json.dumps({"notes": performance}))
        assert main(["score", str(path), *options]) == 0
        return Path(capsys.readouterr().out.strip()).parent
    return run


def starts(folder):
    parts, _ = compare.musicxml_parts(folder / "score.musicxml")
    return sorted((round(n["start_q"], 3), n["pitch"]) for p in parts for n in p["notes"])


def rhythm(folder):
    return json.loads((folder / "score.json").read_text())["rhythm"]


def written(notes):
    return sorted((round(a, 3), p) for a, _, p in notes)


def test_beat_and_time_are_inverse():
    beats = [1., 1.5, 2.1, 2.5]
    assert beat_at(1.8, beats) == pytest.approx(1.5)
    assert beat_at(.5, beats) == pytest.approx(-1)  # continues at the first tempo
    assert beat_at(3.3, beats) == pytest.approx(5)
    for position in (-2., 0., .3, 2.7, 6.):
        assert beat_at(time_at(position, beats), beats) == pytest.approx(position)


@pytest.mark.parametrize("clock", [drifting, slowing])
def test_changing_tempo_is_followed(score, clock):
    notes = melody()
    folder = score(play(clock, notes))
    assert starts(folder) == written(notes)
    assert rhythm(folder)["tempo_followed"] is True
    assert "Followed" in (folder / "report.md").read_text()


def test_steady_playing_keeps_one_tempo(score):
    rng = np.random.default_rng(1)
    performance = play(steady, melody())
    for n in performance:
        n["start_s"] += rng.normal(0, .01)
    folder = score(performance)
    assert rhythm(folder)["tempo_followed"] is False
    assert starts(folder) == written(melody())


def test_steady_option_turns_following_off(score):
    assert rhythm(score(play(drifting, melody()), "--tempo", "steady"))["tempo_followed"] is False


def test_followed_score_keeps_performed_time(score):
    notes = melody()
    folder = score(play(drifting, notes))
    with (folder / "events.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    origin = rhythm(folder)["score_start_s"]
    performed = [n["start_s"] for n in play(drifting, notes)]
    late = [float(r["time_s"]) + origin - performed[int(r["ids"].split()[0])] for r in rows]
    assert max(map(abs, late)) < .06
    midi = pretty_midi.PrettyMIDI(str(folder / "score.mid"))
    assert len(midi.get_tempo_changes()[1]) > 4
    got = sorted((n.pitch, n.start) for i in midi.instruments for n in i.notes)
    want = sorted((int(r["pitch"]), float(r["time_s"])) for r in rows)
    assert np.allclose(got, want, atol=.002)
    # The MusicXML carries the same clock.
    _, tempo = compare.musicxml_parts(folder / "score.musicxml")
    assert len(tempo) > 4


def test_beats_can_be_tapped(score, tmp_path):
    taps = tmp_path / "beats.csv"
    # The second tap is the downbeat, so the first note is a pickup.
    taps.write_text("time_s,downbeat\n" + "".join(
        f"{slowing(b)},{int(b % 4 == 1)}\n" for b in range(21)))
    notes = [(b, b + 1, LINE[b % 8]) for b in range(21)]
    folder = score(play(slowing, notes), "--beats", str(taps), "--meter", "4/4")
    assert starts(folder) == written(notes)
    assert rhythm(folder)["pickup_q"] == 1
    assert "Bar lines" not in (folder / "report.md").read_text()


@pytest.mark.parametrize("text", ["time_s\n1\n", "time_s\n1\n1\n", "beat\n1\n", "time_s\nx\n2\n"])
def test_bad_beats_file(tmp_path, capsys, text):
    path, taps = tmp_path / "performance.json", tmp_path / "beats.csv"
    path.write_text(json.dumps({"notes": play(steady, melody())}))
    taps.write_text(text)
    with pytest.raises(SystemExit) as exc:
        main(["score", str(path), "--beats", str(taps)])
    assert exc.value.code == 2 and "beats.csv" in capsys.readouterr().err
    assert not list(tmp_path.glob("score-*"))


@pytest.mark.parametrize("beats, lead", [(4, 0), (4, 1), (4, 3), (3, 0), (3, 1)])
def test_bar_lines_follow_the_bass(score, beats, lead):
    pickup = [(-i - 1, -i, 67) for i in range(lead)]
    clock = lambda beat: steady(beat + 5)  # silence before the music
    folder = score(play(clock, pickup + melody(12, beats)))
    found = rhythm(folder)
    assert found["meter"] == f"{beats}/4"
    assert found["pickup_q"] == lead
    with (folder / "events.csv").open(newline="") as stream:
        bass = [r for r in csv.DictReader(stream) if int(r["pitch"]) < 50]
    assert {float(r["beat"]) for r in bass} == {1.}


def hands(folder):
    with (folder / "events.csv").open(newline="") as stream:
        return {int(r["pitch"]): r["staff"] for r in csv.DictReader(stream)}


def test_hands_split_where_the_music_does(score):
    # Both hands above middle C, an octave apart.
    high = [n for b in range(16) for n in
            [(b, b + 1, 62 + b % 3), (b, b + 1, 76 + b % 4), (b, b + 1, 79 + b % 4)]]
    staff = hands(score(play(steady, high), "--layout", "piano"))
    assert {p: s for p, s in staff.items() if p < 70} == {62: "2", 63: "2", 64: "2"}
    assert {s for p, s in staff.items() if p > 70} == {"1"}


def test_hands_split_low_down_too(score):
    low = [n for b in range(16) for n in
           [(b, b + 1, 38 + b % 3), (b, b + 1, 54 + b % 4), (b, b + 1, 57 + b % 4)]]
    staff = hands(score(play(steady, low), "--layout", "piano"))
    assert {s for p, s in staff.items() if p < 45} == {"2"}
    assert {s for p, s in staff.items() if p > 50} == {"1"}


def test_followed_tempo_offers_no_single_rival(score):
    data = json.loads((score(play(drifting, melody())) / "score.json").read_text())
    assert data["rhythm"]["tempo_rival"] > .8
    assert not any("fits almost as well" in item for item in data["review"])


def test_followed_tempo_prints_one_mark(score):
    root = ET.parse(score(play(drifting, melody())) / "score.musicxml").getroot()
    assert len(list(root.iter("metronome"))) == 1
    # MuseScore prints a mark for a bare sound element, but not beside blank words.
    assert not root.findall("part/measure/sound")
    assert len(root.findall("part/measure/direction/sound")) == 16


@pytest.mark.parametrize("meter,quarters", [("4/4", 4), ("3/4", 3), ("6/8", 3)])
def test_regular_accents_guide_automatic_meter(meter, quarters):
    from scoreflow.rhythm import infer_grid

    notes = play(steady, [(i/2, (i+1)/2, 60) for i in range(16 * quarters)])
    for i, n in enumerate(notes):
        offset = i % (2 * quarters)
        n["velocity"] = 100 if offset == 0 else 80 if meter == "6/8" and offset == 3 else 60
    found = infer_grid(notes)
    assert found["accent_grid"] and found["meter"] == meter
    assert found["qpm"] == pytest.approx(100)
    assert found["phase_s"] == pytest.approx(.5)
    assert not infer_grid(notes, qpm=90)["accent_grid"]
    assert not infer_grid(notes, phase=.2)["accent_grid"]
    assert not infer_grid(notes, tempo="follow")["accent_grid"]
    assert not infer_grid([dict(n, velocity=70) for n in notes])["accent_grid"]
