"""Supplied stems are verified against the mix before any inference."""

import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from scoreflow import transcribe
from scoreflow.__main__ import main

RATE = 22050


def tone(freq, seconds=2., rate=RATE):
    t = np.arange(round(seconds * rate)) / rate
    return .2 * np.sin(2 * np.pi * freq * t) * np.exp(-3 * (t % .5))


@pytest.fixture
def mix(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    parts = {"vocals": tone(440), "bass": tone(110), "drums": tone(1800)}
    Path("stems").mkdir()
    for name, samples in parts.items():
        sf.write(f"stems/{name}.wav", samples, RATE, subtype="FLOAT")
    sf.write("mix.wav", sum(parts.values()), RATE, subtype="FLOAT")
    heard = []

    def load(engine, device, models_dir):
        def infer(audio):
            heard.append((audio.stem, sf.info(audio).duration))
            pitch = {"vocals": 69, "bass": 45, "drums": 36}.get(audio.stem, 60)
            return [("Model", 0, False, [(0., .4, pitch, 90)])], {}
        return infer, {"device": "cpu", "version": "test"}

    monkeypatch.setattr(transcribe, "load_engine", load)
    return heard


def run(*options, engine="basic-pitch"):
    return main(["transcribe", "mix.wav", "--run", "take", "--engine", engine,
                 "--separation", "stems", "--stems-dir", "stems", *options])


def saved(capsys):
    return json.loads(Path(capsys.readouterr().out.strip()).read_text())


def test_each_stem_is_transcribed_as_its_own_part(mix, capsys):
    before = {p.name: p.read_bytes() for p in Path("stems").iterdir()}
    assert run() == 0
    data = saved(capsys)
    # Basic Pitch hears pitches in drum hits, so that stem is left out.
    assert [name for name, _ in mix] == ["bass", "vocals"]
    assert {(n["part"], n["pitch"]) for n in data["notes"]} == {("bass", 45), ("vocals", 69)}
    check = data["separation"]
    assert check["skipped"] == ["drums"]
    assert check["correlation"] > .999 and check["lag_s"] == 0
    assert set(check["sha256"]) == {"vocals", "bass", "drums"}
    assert data["source"] == "mix.wav"
    assert {p.name: p.read_bytes() for p in Path("stems").iterdir()} == before


def test_dettato_reads_the_drum_stem(mix, capsys):
    assert run("--models-dir", "x", engine="dettato") == 0
    assert "drums" in {n["part"] for n in saved(capsys)["notes"]}


def test_excerpt_cuts_every_stem(mix, capsys):
    assert run("--start-s", "0.5", "--end-s", "1.5") == 0
    assert [seconds for _, seconds in mix] == [1., 1.]
    assert saved(capsys)["separation"]["correlation"] > .999


def test_stem_at_another_rate_is_accepted(mix):
    sf.write("stems/vocals.wav", tone(440, rate=44100), 44100, subtype="FLOAT")
    assert run() == 0


def rejected(capsys, message, *options):
    with pytest.raises(SystemExit) as exc:
        run(*options)
    assert exc.value.code == 2 and message in capsys.readouterr().err
    assert not Path("runs").exists()


def test_stems_from_another_recording_are_rejected(mix, capsys):
    sf.write("stems/bass.wav", tone(330), RATE, subtype="FLOAT")
    rejected(capsys, "do not add up to the recording")


def test_missing_stem_is_rejected(mix, capsys):
    Path("stems/bass.wav").unlink()
    rejected(capsys, "do not add up to the recording")


def test_late_stems_are_rejected(mix, capsys):
    for path in Path("stems").iterdir():
        samples, rate = sf.read(path)
        sf.write(path, np.concatenate([np.zeros(441), samples[:-441]]), rate, subtype="FLOAT")
    rejected(capsys, "0.020 s late")


def test_stem_of_another_length_is_rejected(mix, capsys):
    sf.write("stems/bass.wav", tone(110, 1.5), RATE, subtype="FLOAT")
    rejected(capsys, "length")


def test_stem_folder_is_required(mix, capsys):
    with pytest.raises(SystemExit):
        main(["transcribe", "mix.wav", "--run", "take", "--engine", "basic-pitch",
              "--separation", "stems"])
    assert "--stems-dir" in capsys.readouterr().err


def test_empty_stem_folder_is_rejected(mix, capsys):
    for path in Path("stems").iterdir():
        path.unlink()
    rejected(capsys, "No stems")


def performance(path, notes):
    path.write_text(json.dumps({"sha256": "x", "notes": [
        dict(id=i, track=t, part=part, is_drum=False, start_s=s, end_s=s + .4, pitch=p,
             velocity=80) for i, (t, part, s, p) in enumerate(notes)]}))
    return str(path)


def test_benchmark_counts_leaked_duplicates_and_parts(tmp_path, capsys):
    direct = performance(tmp_path / "direct.json", [(0, "vocals", 0., 60), (0, "vocals", 1., 40)])
    stems = performance(tmp_path / "stems.json", [
        (0, "vocals", 0., 60), (1, "bass", .02, 60), (1, "bass", 1., 40)])
    truth = tmp_path / "truth.csv"
    truth.write_text("time_s,pitch,duration_s,part\n0,60,0.4,vocals\n1,40,0.4,bass\n")
    assert main(["benchmark", direct, stems, "--truth", str(truth),
                 "--output", str(tmp_path)]) == 0
    first, second = saved(capsys)["performances"]
    assert (first["duplicates"], second["duplicates"]) == (0, 1)
    assert first["part_aware"]["onset_pitch"]["f1"] == .5
    assert second["part_aware"]["onset_pitch"]["f1"] == .8
    assert second["part_f1"] == {"bass": pytest.approx(2 / 3), "vocals": 1}


@pytest.fixture
def studio(mix):
    """A Studio gallery with one separation of the mix and one of something else."""
    gallery = Path("studio/audio")
    gallery.mkdir(parents=True)
    for group, scale in (("good", 1.), ("other", .3)):
        for role in ("vocals", "bass", "drums"):
            samples, rate = sf.read(f"stems/{role}.wav")
            if group == "other" and role == "bass":
                samples = samples[::-1]
            sf.write(gallery / f"{group}-{role}.wav", samples * scale, rate, subtype="FLOAT")
            (gallery / f"{group}-{role}.json").write_text(json.dumps(
                {"workflow": "separate", "group_id": group, "role": role, "prompt": f"{group} take",
                 "created_at": "2026-12-28"}))
    (gallery / "speech.json").write_text('{"workflow": "speech"}')
    return gallery


def run_studio(*options):
    return main(["transcribe", "mix.wav", "--run", "take", "--engine", "basic-pitch",
                 "--separation", "studio", "--studio-dir", "studio", *options])


def test_studio_group_is_used(studio, capsys):
    before = {p.name: p.read_bytes() for p in studio.iterdir()}
    assert run_studio("--studio-group", "good") == 0
    data = saved(capsys)
    assert {n["part"] for n in data["notes"]} == {"bass", "vocals"}
    assert data["separation"]["studio_group"] == "good"
    assert {p.name: p.read_bytes() for p in studio.iterdir()} == before


@pytest.mark.parametrize("options, message", [
    ([], "other take"), (["--studio-group", "nope"], "good take"),
    (["--studio-group", "other"], "do not add up")])
def test_studio_group_must_be_named_and_match(studio, capsys, options, message):
    with pytest.raises(SystemExit) as exc:
        run_studio(*options)
    assert exc.value.code == 2 and message in capsys.readouterr().err
    assert not Path("runs").exists()


def test_studio_group_with_two_clips_for_one_role(studio, capsys):
    (studio / "extra.json").write_text(json.dumps(
        {"workflow": "separate", "group_id": "good", "role": "bass"}))
    with pytest.raises(SystemExit):
        run_studio("--studio-group", "good")
    assert "two clips" in capsys.readouterr().err
