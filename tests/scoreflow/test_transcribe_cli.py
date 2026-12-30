"""Offline controls for the performance adapters and paired reports."""

import json
from pathlib import Path

import pretty_midi
import pytest
import soundfile as sf

from scoreflow import transcribe
from scoreflow.__main__ import main
from scoreflow.evaluate import load_events
from tests import sample_audio


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    audio, _ = sample_audio.make_validation(tmp_path)
    return audio


def fake_engine(engine, device, models_dir):
    def infer(audio):
        assert sf.info(audio).duration == pytest.approx(1.)
        return [("Keys", 1, False, [(0., .4, 60, 90), (0., .75, 64, 80)]),
                ("Kit", 0, True, [(.5, .6, 36, 100)])], {}
    return infer, {"device": "cpu", "version": "test"}


def test_transcribe_excerpt_and_benchmark(source, monkeypatch, capsys):
    monkeypatch.setattr(transcribe, "load_engine", fake_engine)
    before = source.read_bytes()
    paths = []
    for engine in ("basic-pitch", "dettato"):
        args = ["transcribe", str(source), "--engine", engine, "--run", engine,
                "--start-s", "0.5", "--end-s", "1.5"]
        assert main(args) == 0
        path = Path(capsys.readouterr().out.strip())
        paths.append(str(path))
        assert len(load_events(path)) == 2
        assert len(load_events(path.with_suffix(".mid"))) == 2
        midi = pretty_midi.PrettyMIDI(str(path.with_suffix(".mid")))
        assert [i.is_drum for i in midi.instruments] == [False, True]
        assert midi.instruments[0].program == 1
        assert json.loads(path.read_text())["original"]["start_s"] == .5
        with pytest.raises(SystemExit) as error:
            main(args)
        assert error.value.code == 2
    assert source.read_bytes() == before
    assert main(["benchmark", *paths]) == 0
    report = json.loads(Path(capsys.readouterr().out.strip()).read_text())
    assert report["agreement_f1"] == 1 and report["truth"] is None
    assert all("accuracy" not in item for item in report["performances"])
    labels = Path("labels.csv")
    labels.write_text("time_s,pitch,duration_s\n0,60,0.4\n")
    assert main(["benchmark", *paths, "--truth", str(labels)]) == 0
    result = json.loads(Path(capsys.readouterr().out.strip()).read_text())
    assert result["performances"][0]["accuracy"]["onset_pitch"]["precision"] == .5


@pytest.mark.parametrize("options", [["--run", "../escape"], ["--end-s", "99"],
                                    ["--start-s", "1", "--end-s", "1"],
                                    ["--models-dir", "missing"], []])
def test_bad_request_leaves_no_run(source, options):
    with pytest.raises(SystemExit) as exc:
        main(["transcribe", str(source), "--engine", "dettato", "--run", "test", *options])
    assert exc.value.code == 2
    assert not Path("runs").exists()


def test_different_recordings_rejected(tmp_path):
    paths = []
    for name in ("a", "b"):
        path = tmp_path / (name + ".json")
        path.write_text(json.dumps({"notes": [], "sha256": name}))
        paths.append(str(path))
    with pytest.raises(SystemExit) as exc:
        main(["benchmark", *paths, "--output", str(tmp_path)])
    assert exc.value.code == 2
    assert not list(tmp_path.glob("benchmark-*"))


def test_auto_retries_same_engine_on_cpu(source, monkeypatch, capsys):
    calls = []

    def load(engine, device, models_dir):
        calls.append((engine, device))
        return fake_engine(engine, device, models_dir)[0], {
            "device": "cpu" if device == "cpu" else "cuda"}

    real_run = transcribe.run

    def fail_cuda(audio, folder, infer, engine, metadata):
        if metadata["device"] == "cuda":
            raise RuntimeError("CUDA out of memory")
        return real_run(audio, folder, infer, engine, metadata)

    monkeypatch.setattr(transcribe, "load_engine", load)
    monkeypatch.setattr(transcribe, "run", fail_cuda)
    assert main(["transcribe", str(source), "--engine", "dettato",
                 "--run", "retry", "--end-s", "1"]) == 0
    assert calls == [("dettato", "auto"), ("dettato", "cpu")]
    data = json.loads(Path(capsys.readouterr().out.strip()).read_text())
    assert data["fallback_reason"] == "CUDA out of memory"
