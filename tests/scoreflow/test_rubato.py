"""The Rubato adapter around a stand-in for its separate environment."""

import hashlib
import json
from pathlib import Path
import subprocess

import pretty_midi
import pytest
import soundfile as sf

from scoreflow import rubato
from scoreflow.__main__ import main
from tests import sample_audio


@pytest.fixture
def worker(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    sample_audio.make_validation(tmp_path)
    Path("models").mkdir()
    Path("models/rubato.ckpt").write_bytes(b"weights")
    monkeypatch.setattr(rubato, "CHECKPOINT_SHA256", hashlib.sha256(b"weights").hexdigest())
    calls = []

    def run(command, **options):
        calls.append(command)
        assert command[0] == str(Path(__file__).resolve())
        if command[1] == "-c":
            return subprocess.CompletedProcess(command, 0, '{"version": "0.3.1", "cuda": false}', "")
        if command[2] == "rubato.cli":
            assert sf.info(command[4]).subtype == "PCM_16"
            mode, out = command[command.index("--mode") + 1], command[command.index("--out-dir") + 1]
            Path(out, f"take.{mode}.txt").write_text(mode)
        else:
            mode, _, target = command[3:]
            if mode == "score":
                Path(target).write_text("<score-partwise/>")
            else:
                midi = pretty_midi.PrettyMIDI()
                midi.instruments.append(pretty_midi.Instrument(0))
                midi.instruments[0].notes.append(pretty_midi.Note(70, 60, .5, 1.))
                midi.write(target)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(rubato.subprocess, "run", run)
    return calls


def go(*options):
    return main(["transcribe", "validation-render.wav", "--run", "take", "--engine", "rubato",
                 "--worker", __file__, "--models-dir", "models", *options])


def test_performance_and_score_are_saved(worker, capsys):
    assert go() == 0
    path = Path(capsys.readouterr().out.strip())
    data = json.loads(path.read_text())
    assert [(n["part"], n["pitch"], n["start_s"]) for n in data["notes"]] == [
        ("Piano", 60, pytest.approx(.5, abs=.01))]
    assert data["version"] == "0.3.1" and data["device"] == "cpu"
    assert data["peak_process_bytes"] is None  # the model ran in another process
    assert (path.parent / "rubato.musicxml").read_text() == "<score-partwise/>"
    assert "files" not in data["info"]


@pytest.mark.parametrize("options, message", [
    (["--models-dir", "missing"], "rubato.ckpt"), (["--device", "cuda"], "CUDA"),
    (["--separation", "stems", "--stems-dir", "models"], "separation")])
def test_bad_request_leaves_no_run(worker, capsys, options, message):
    with pytest.raises(SystemExit) as exc:
        go(*options)
    assert exc.value.code == 2 and message in capsys.readouterr().err
    assert not Path("runs").exists()


def test_unknown_checkpoint_is_refused(worker, capsys):
    Path("models/rubato.ckpt").write_bytes(b"other")
    with pytest.raises(SystemExit):
        go()
    assert "checksum" in capsys.readouterr().err
    assert not worker


def test_worker_is_required(worker, capsys):
    with pytest.raises(SystemExit):
        main(["transcribe", "validation-render.wav", "--run", "take", "--engine", "rubato",
              "--models-dir", "models"])
    assert "--worker" in capsys.readouterr().err


def test_worker_error_is_shown(worker, monkeypatch, capsys):
    def fail(command, **options):
        raise subprocess.CalledProcessError(1, command, stderr="No module named rubato")

    monkeypatch.setattr(rubato.subprocess, "run", fail)
    with pytest.raises(SystemExit):
        go()
    assert "No module named rubato" in capsys.readouterr().err


def test_doctor_checks_the_worker(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(rubato, "call", lambda command: 'noise\n{"version": "1.0", "torch": "2", "cuda": false}\n')
    (tmp_path / "rubato.ckpt").write_bytes(b"other")
    command = ["doctor", "--device", "cpu", "--worker", __file__]
    assert main(command) == 0
    found = json.loads(capsys.readouterr().out)["rubato"]
    assert found == {"version": "1.0", "torch": "2", "cuda": False, "checkpoint": None}
    assert main([*command, "--models-dir", str(tmp_path)]) == 2
    status = json.loads(capsys.readouterr().out)
    assert status["rubato"]["checkpoint"] is False and "checksum" in status["errors"][0]


def test_doctor_explains_a_broken_worker(monkeypatch, capsys):
    def broken(command):
        raise ValueError("Rubato worker failed: No module named rubato")
    monkeypatch.setattr(rubato, "call", broken)
    assert main(["doctor", "--device", "cpu", "--worker", __file__]) == 2
    assert "No module named rubato" in json.loads(capsys.readouterr().out)["errors"][0]
