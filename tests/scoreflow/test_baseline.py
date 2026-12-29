"""Synthetic controls for the offline CPU milestone."""

import json
from pathlib import Path

import pretty_midi
import pytest

import compare
from scoreflow.__main__ import main
from scoreflow.evaluate import evaluate
from tests import sample_audio


def csv_file(path, rows):
    path.write_text("time_s,pitch,duration_s,part\n" + rows, encoding="utf-8")
    return path


def test_midi_chord_and_part_leakage(tmp_path):
    truth = csv_file(tmp_path / "labels.csv", "1,60,1,A\n1,64,1,A\n1,67,1,B\n")
    midi = pretty_midi.PrettyMIDI(initial_tempo=90)
    for part, pitches in [("A", [60, 67]), ("B", [64])]:
        instrument = pretty_midi.Instrument(0, name=part)
        instrument.notes.extend(pretty_midi.Note(80, pitch, 1., 2.) for pitch in pitches)
        midi.instruments.append(instrument)
    path = tmp_path / "chord.mid"
    midi.write(str(path))
    result = evaluate(path, truth, by_part=True)
    assert result["pooled"]["onset_pitch_offset"]["f1"] == 1
    assert result["part_aware"]["onset_pitch"]["f1"] == pytest.approx(1/3)


def test_latency_and_note_ends(tmp_path):
    truth = csv_file(tmp_path / "truth.csv", "0,60,1,A\n")
    pred = csv_file(tmp_path / "pred.csv", "0.2,60,0.4,A\n")
    assert evaluate(pred, truth)["pooled"]["onset_pitch"]["f1"] == 0
    corrected = evaluate(pred, truth, .2)["pooled"]
    assert corrected["onset_pitch"]["f1"] == 1
    assert corrected["onset_pitch_offset"]["f1"] == 0


def test_unison_one_to_one_and_missing_duration(tmp_path):
    truth = csv_file(tmp_path / "truth.csv", "0,60,,A\n0,60,,B\n")
    pred = csv_file(tmp_path / "pred.csv", "0,60,1,C\n")
    result = evaluate(pred, truth, by_part=True)
    assert result["pooled"]["onset_pitch"]["recall"] == .5
    assert result["part_aware"]["onset_pitch"]["f1"] == 0
    assert result["pooled"]["onset_pitch_offset"] is None


def test_empty_prediction_and_no_overwrite(tmp_path, capsys):
    truth = csv_file(tmp_path / "truth.csv", "0,60,1,A\n")
    pred = csv_file(tmp_path / "empty.csv", "")
    inputs = [p.read_bytes() for p in (truth, pred)]
    command = ["evaluate", str(pred), "--truth", str(truth), "--output", str(tmp_path)]
    assert main(command) == 0
    first = Path(capsys.readouterr().out.strip())
    before = first.read_bytes()
    assert main(command) == 0
    second = Path(capsys.readouterr().out.strip())
    assert first != second and first.read_bytes() == before
    assert json.loads(second.with_suffix(".json").read_text())["pooled"]["onset_pitch"]["f1"] == 0
    assert inputs == [p.read_bytes() for p in (truth, pred)]


def test_empty_truth_rejected(tmp_path):
    empty = csv_file(tmp_path / "empty.csv", "")
    with pytest.raises(SystemExit) as error:
        main(["evaluate", str(empty), "--truth", str(empty)])
    assert error.value.code == 2


def test_doctor_cpu(tmp_path, capsys):
    (tmp_path / "test.onnx").write_bytes(b"abc")
    assert main(["doctor", "--device", "cpu", "--models-dir", str(tmp_path)]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["device"]["selected"] == "cpu"
    assert status["models_sha256"]["test.onnx"].startswith("ba7816bf")


def test_pdf_timeout_keeps_diagnostics(tmp_path, capsys, monkeypatch):
    import subprocess

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("MuseScore", 45)

    monkeypatch.setattr("scoreflow.engrave.subprocess.run", timeout)
    assert main(["doctor", "--device", "cpu", "--probe-pdf", "--output", str(tmp_path),
                 "--musescore", __file__]) == 2
    status = json.loads(capsys.readouterr().out)
    assert status["device"]["selected"] == "cpu"
    assert "timed out" in status["errors"][0]


def test_detector_control(tmp_path, capsys):
    audio, events = sample_audio.make_validation(tmp_path)
    compare.check_main([str(audio), str(events), "--cache", str(tmp_path / "cache"),
                        "--output", str(tmp_path)])
    report = Path(capsys.readouterr().out.strip()).with_suffix(".json")
    result = json.loads(report.read_text(encoding="utf-8"))["detector_check"]
    assert result["matched"] == result["written_events"] == 14
    assert result["f1"] == 1 and not result["issues"]
