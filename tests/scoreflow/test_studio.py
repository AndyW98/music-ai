"""Separation by a running Unsloth Studio, against a stand-in server."""

import json
from pathlib import Path

import pytest
import soundfile as sf

from scoreflow import transcribe
from scoreflow.__main__ import main
from tests.scoreflow.fake_studio import DEMUCS, KEY, ROFORMER, running
from tests.scoreflow.test_stems import RATE, tone


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UNSLOTH_API_KEY", KEY)
    # A proxy for the internet must not see calls to this computer.
    monkeypatch.setenv("HTTP_PROXY", "http://192.0.2.1:9")
    sf.write("mix.wav", tone(440), RATE, subtype="FLOAT")

    def load(engine, device, models_dir):
        return (lambda audio: ([("Model", 0, False, [(0., .4, 69, 90)])], {}),
                {"device": "cpu", "version": "test"})

    monkeypatch.setattr(transcribe, "load_engine", load)
    with running() as server:
        yield server


def run(studio, *options, model=DEMUCS):
    return main(["transcribe", "mix.wav", "--run", "take", "--engine", "basic-pitch", "--separation",
                 "studio", "--studio-url", studio.url, "--studio-model", model, *options])


def refused(capsys, *args, **kwargs):
    with pytest.raises(SystemExit) as exc:
        run(*args, **kwargs)
    assert exc.value.code == 2 and not Path("runs").exists()
    return capsys.readouterr().err


def test_recording_is_separated_and_every_stem_transcribed(studio, capsys):
    before = Path("mix.wav").read_bytes()
    assert run(studio) == 0
    out = capsys.readouterr().out
    data = json.loads(Path(out.strip()).read_text())
    assert {n["part"] for n in data["notes"]} == {"vocals", "bass"}
    found = data["separation"]
    assert found["studio_model"] == DEMUCS and found["studio_group"] == "b" * 32
    assert found["correlation"] > .999 and found["skipped"] == ["drums"]
    assert {p.name for p in Path("runs/take/stems").iterdir()} == {
        "vocals.wav", "bass.wav", "drums.wav"}
    assert studio.sent == before == Path("mix.wav").read_bytes()
    (request,) = studio.called("/audio/run")
    assert request["workflow"] == "separate" and request["model"] == DEMUCS
    assert request["inputs"] == {"source": {"input_id": "a" * 32}}
    assert KEY not in json.dumps(data) + out


def test_model_is_loaded_only_when_it_is_not_already(studio):
    studio.loaded = DEMUCS
    run(studio)
    assert studio.called("/load") == []
    studio.loaded = "other"
    run(studio, "--run", "second")
    (request,) = studio.called("/load")
    assert request["model_path"] == DEMUCS


def test_only_the_excerpt_is_sent(studio):
    run(studio, "--start-s", ".5", "--end-s", "1.5")
    import io
    assert sf.info(io.BytesIO(studio.sent)).duration == 1
    assert sf.info("runs/take/stems/vocals.wav").duration == 1
    assert sf.info("runs/take/excerpt.wav").duration == 1


def test_only_chosen_stems_are_transcribed(studio, capsys):
    run(studio, "--keep-stems", "vocals")
    data = json.loads(Path(capsys.readouterr().out.strip()).read_text())
    assert {n["part"] for n in data["notes"]} == {"vocals"}
    assert set(data["separation"]["skipped"]) == {"drums", "bass"}


def test_missing_chosen_stem_names_the_others(studio, capsys):
    message = refused(capsys, studio, "--keep-stems", "piano")
    assert "piano" in message and "vocals" in message


def test_a_chosen_stem_can_name_alternatives(studio, capsys):
    studio.shares = {"vocals": .5, "bass": .2, "other": .3}
    run(studio, "--keep-stems", "vocals,piano/other,guitar/other")
    data = json.loads(Path(capsys.readouterr().out.strip()).read_text())
    assert {n["part"] for n in data["notes"]} == {"vocals", "other"}


def test_singing_stays_one_part(studio, capsys, monkeypatch):
    def load(engine, device, models_dir):
        tracks = [("Voice", 52, False, [(0., .4, 69, 90)]), ("Violin", 40, False, [(.5, .9, 71, 90)]),
                  ("Drums", 0, True, [(0., .1, 38, 90)])]
        return (lambda audio: (tracks, {})), {"device": "cpu", "version": "test"}
    monkeypatch.setattr(transcribe, "load_engine", load)
    run(studio)
    notes = json.loads(Path(capsys.readouterr().out.strip()).read_text())["notes"]
    assert [n["pitch"] for n in notes if n["part"] == "vocals"] == [69, 71]
    assert {n["part"] for n in notes if "vocals" in n["part"] and not n["is_drum"]} == {"vocals"}
    assert "bass Violin" in {n["part"] for n in notes}


def test_model_must_be_downloaded_and_separate_instruments(studio, capsys):
    assert "Download" in refused(capsys, studio, model=ROFORMER)
    assert "HTDemucs" in refused(capsys, studio, model="audio-cpp/audio.cpp-gguf/Speech-GGUF")
    assert studio.called("/load") == [] and studio.called("/audio/inputs") == []


def test_problems_are_explained(studio, capsys, monkeypatch):
    studio.load_error = "Not enough GPU memory"
    assert "Not enough GPU memory" in refused(capsys, studio)
    studio.load_error = None
    studio.shares = {"vocals": .5}
    monkeypatch.setitem(studio.shares, "../bad", .5)
    assert "unexpected" in refused(capsys, studio).lower()
    monkeypatch.setenv("UNSLOTH_API_KEY", "sk-unsloth-wrong")
    message = refused(capsys, studio)
    assert "API key" in message and "sk-unsloth-wrong" not in message
    monkeypatch.delenv("UNSLOTH_API_KEY")
    assert "API key" in refused(capsys, studio)


def test_stems_must_add_up(studio, capsys, monkeypatch):
    from tests.scoreflow import fake_studio
    real = fake_studio.sf.write
    monkeypatch.setattr(fake_studio.sf, "write", lambda f, x, r, **k: real(f, x[::-1], r, **k))
    assert "do not add up" in refused(capsys, studio)


def test_studio_that_is_not_running(studio, capsys):
    class Gone:
        url = "http://127.0.0.1:9"
    assert "not answering" in refused(capsys, Gone)
    for url in ("ftp://x", "127.0.0.1:8888", "http://user:pass@127.0.0.1:1"):
        Gone.url = url
        assert "address" in refused(capsys, Gone)


def test_studio_command_lists_models(studio, capsys):
    assert main(["studio", "--studio-url", studio.url]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["ready"] and found["loaded"] == "unsloth/some-chat-model"
    assert [(m["id"], m["downloaded"]) for m in found["models"]] == [(DEMUCS, True), (ROFORMER, False)]
    assert main(["studio", "--studio-url", "http://127.0.0.1:9"]) == 2
    assert not json.loads(capsys.readouterr().out)["ready"]


def test_part_name_labels_a_solo_recording(studio, capsys):
    main(["transcribe", "mix.wav", "--run", "solo", "--engine", "basic-pitch", "--part-name", "Vocals"])
    data = json.loads(Path(capsys.readouterr().out.strip()).read_text())
    assert {n["part"] for n in data["notes"]} == {"Vocals"}


def test_wrong_option_combinations(studio, capsys):
    assert "--studio-group" in refused(capsys, studio, "--studio-group", "x")
    with pytest.raises(SystemExit):
        main(["transcribe", "mix.wav", "--run", "x", "--engine", "basic-pitch",
              "--studio-model", DEMUCS])
    assert "--separation studio" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["transcribe", "mix.wav", "--run", "x", "--engine", "basic-pitch",
              "--keep-stems", "vocals"])
    assert "--keep-stems" in capsys.readouterr().err
