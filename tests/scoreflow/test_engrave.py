"""PDF export around a stand-in for MuseScore, which CI does not have."""

import json
from pathlib import Path
import subprocess

import pytest

from scoreflow import engrave
from scoreflow.__main__ import main

NOTES = [dict(id=i, track=0, part="Keys", is_drum=False, start_s=i * .6, end_s=(i + 1) * .6,
              pitch=60 + i, velocity=80) for i in range(8)]


@pytest.fixture
def performance(tmp_path):
    path = tmp_path / "my take" / "performance.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"notes": NOTES}))
    return path


def fake(monkeypatch, content=b"%PDF-1.4\n...\n%%EOF\n", error=None):
    calls = []

    def run(command, **options):
        calls.append((command, options))
        if error:
            raise error
        Path(command[2]).write_bytes(content)

    monkeypatch.setattr(engrave.subprocess, "run", run)
    return calls


def test_score_pdf(performance, monkeypatch, capsys):
    calls = fake(monkeypatch)
    assert main(["score", str(performance), "--engrave", "pdf", "--musescore", __file__]) == 0
    folder = Path(capsys.readouterr().out.strip()).parent
    (command, options), = calls
    assert command == [str(Path(__file__).resolve()), "-o", str(folder.resolve() / "score.pdf"),
                       str(folder.resolve() / "score.musicxml")]
    assert options["timeout"] == 120
    assert json.loads((folder / "score.json").read_text())["pdf"] == "score.pdf"


@pytest.mark.parametrize("code", [1320, 40])
def test_score_that_musescore_cannot_read(performance, monkeypatch, capsys, code):
    fake(monkeypatch, error=subprocess.CalledProcessError(code, "MuseScore"))
    assert main(["score", str(performance), "--engrave", "pdf", "--musescore", __file__]) == 2
    assert "could not read score.musicxml" in capsys.readouterr().err


@pytest.mark.parametrize("problem", [
    {"error": subprocess.TimeoutExpired("MuseScore", 120)},
    {"error": subprocess.CalledProcessError(1, "MuseScore", stderr=b"no fonts")},
    {"content": b"%PDF-1.4 cut off"}, {"content": b""}])
def test_failed_pdf_keeps_score_and_exits_2(performance, monkeypatch, capsys, problem):
    fake(monkeypatch, **problem)
    assert main(["score", str(performance), "--engrave", "pdf", "--musescore", __file__]) == 2
    output = capsys.readouterr()
    folder = Path(output.out.strip()).parent
    assert "PDF export failed" in output.err
    assert "PDF export failed" in (folder / "report.md").read_text()
    assert sorted(p.name for p in folder.iterdir()) == [
        "events.csv", "report.md", "score.json", "score.mid", "score.musicxml"]


def test_missing_musescore_is_reported_before_writing(performance, monkeypatch, capsys):
    monkeypatch.setattr(engrave.shutil, "which", lambda name: None)
    monkeypatch.setattr(engrave, "INSTALLED", ())
    with pytest.raises(SystemExit) as exc:
        main(["score", str(performance), "--engrave", "pdf"])
    assert exc.value.code == 2 and "--musescore" in capsys.readouterr().err
    assert list(performance.parent.iterdir()) == [performance]


def test_no_pdf_unless_requested(performance, monkeypatch, capsys):
    calls = fake(monkeypatch)
    assert main(["score", str(performance)]) == 0
    assert not calls


def test_engrave_existing_score(tmp_path, monkeypatch, capsys):
    calls = fake(monkeypatch)
    source = tmp_path / "rubato.musicxml"
    source.write_text("<score-partwise/>")
    for number in ("001", "002"):
        assert main(["engrave", str(source), "--musescore", __file__]) == 0
        pdf = Path(capsys.readouterr().out.strip())
        assert pdf == tmp_path / f"pdf-{number}" / "rubato.pdf" and pdf.is_file()
    assert calls[0][0][3] == str(source.resolve())


def test_engrave_failure_leaves_nothing(tmp_path, monkeypatch, capsys):
    source = tmp_path / "a.musicxml"
    source.write_text("<score-partwise/>")
    fake(monkeypatch, error=subprocess.TimeoutExpired("MuseScore", 120))
    for path in (source, tmp_path / "missing.musicxml"):
        with pytest.raises(SystemExit) as error:
            main(["engrave", str(path), "--musescore", __file__])
        assert error.value.code == 2
    assert [p.name for p in tmp_path.iterdir()] == ["a.musicxml"]


def test_engrave_needs_musescore(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("scoreflow.engrave.shutil.which", lambda name: None)
    monkeypatch.setattr("scoreflow.engrave.INSTALLED", ())
    (tmp_path / "a.musicxml").write_text("<score-partwise/>")
    with pytest.raises(SystemExit):
        main(["engrave", str(tmp_path / "a.musicxml")])
    assert "MuseScore not found" in capsys.readouterr().err
