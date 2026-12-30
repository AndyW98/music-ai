"""Jobs, uploads, settings and forms of the local web page, with stand-in engines."""

from http.client import HTTPConnection
import io
import json
import os
from pathlib import Path
import sys
import threading
import time
from urllib.parse import quote

import numpy as np
import pytest
import soundfile as sf

from scoreflow.rhythm import KEYS
from scoreflow.web import server as web
from scoreflow.web.interview import METERS, catalogue, plan
from tests.scoreflow.fake_studio import DEMUCS, KEY, ROFORMER, running
from tests.scoreflow.test_web import Client, plant

# The real command line around engines that need no models. The run name picks the behaviour.
STAND_IN = '''
import sys, time
from pathlib import Path
from scoreflow import rubato, transcribe
from scoreflow.__main__ import main

name = next((a[6:] for a in sys.argv if a.startswith("--run=")), "")

def infer(audio):
    print("half way", file=sys.stderr, flush=True)
    if name.startswith("broken"):
        raise RuntimeError("model broke")
    while name.startswith("slow") and not Path("go").exists():
        time.sleep(.02)
    notes = [(i / 2, i / 2 + .5, 60 + i % 5, 80) for i in range(16)]
    files = {"rubato.musicxml": b"<score-partwise/>"} if "--engine=rubato" in sys.argv else {}
    return [("Piano", 0, False, notes)], {"files": files}

meta = lambda *a: (infer, {"device": "cpu", "version": "0"})
transcribe.load_engine = rubato.load = meta
raise SystemExit(main())
'''


class Page(Client):
    def post(self, path, body=None, raw=None, **headers):
        sent = {"Cookie": self.cookie, "X-SF-Token": self.server.token,
                "Content-Type": "application/json"}
        sent |= {name.replace("_", "-"): value for name, value in headers.items()}
        connection = HTTPConnection("127.0.0.1", self.port, timeout=30)
        connection.request("POST", path, raw if raw is not None else json.dumps(body or {}),
                           {k: v for k, v in sent.items() if v is not None})
        response = connection.getresponse()
        response.body = response.read()
        connection.close()
        response.data = json.loads(response.body)
        return response

    def start(self, kind, **form):
        response = self.post(f"/api/{kind}", form)
        assert response.status == 200, response.data
        return response.data["id"]

    def wait(self, job, *states):
        states = states or ("done", "failed", "cancelled")
        for _ in range(1500):
            data = self.json(f"/api/jobs/{job}")
            if data["state"] in states:
                return data
            time.sleep(.02)
        raise AssertionError(data)


def wav(seconds=2., rate=44100):
    stream = io.BytesIO()
    sf.write(stream, .3 * np.sin(np.arange(int(seconds * rate)) / 20), rate, format="WAV")
    return stream.getvalue()


@pytest.fixture
def page(tmp_path):
    script = tmp_path / "stand_in.py"
    script.write_text(STAND_IN)
    server = web.create_server(tmp_path, port=0, program=[sys.executable, str(script)])
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
    thread.start()
    yield Page(server)
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def audio(page):
    return page.post("/api/upload?name=take.wav", raw=wav()).data["path"]


# Requests that change something

def test_post_needs_header_and_cookie(page):
    for headers in ({"X_SF_Token": None}, {"X_SF_Token": "wrong"}, {"Cookie": None}):
        assert page.post("/api/settings", {}, **headers).status == 403
    assert page.post("/api/settings", {}, Host="evil.example").status == 403
    assert page.post("/api/settings", {}, Content_Type="text/plain").status == 400
    assert page.post("/api/settings", raw="[1]").status == 400
    assert page.post("/api/settings", raw="{").status == 400
    assert page.post("/api/nothing").status == 404


def test_page_carries_the_header_token(page):
    assert page.server.token.encode() in page.get("/").body


# Uploads

def test_upload_is_kept_byte_for_byte(page, tmp_path):
    data = wav()
    found = page.post("/api/upload?name=My%20take.wav", raw=data).data
    path = tmp_path / found["path"]
    assert path.read_bytes() == data and path.name == "My take.wav"
    assert path.relative_to(tmp_path).parts[:2] == ("work", "uploads")
    assert found["audio"]["duration_s"] == 2 and found["audio"]["rate"] == 44100
    assert page.file(found["path"]).body == data
    assert [u["path"] for u in page.json("/api/uploads")["files"]] == [found["path"]]


@pytest.mark.parametrize("name, kept", [
    ("../../evil.wav", "evil.wav"), ("..\\..\\evil.wav", "evil.wav"), ("a:b?.wav", "a_b_.wav"),
    ("CON.wav", "_CON.wav"), ("..", "file"), ("", "file"), ("x. ", "x"), ("é.wav", "é.wav")])
def test_upload_names_are_made_safe(page, tmp_path, name, kept):
    found = page.post(f"/api/upload?name={quote(name)}", raw=b"x").data
    assert (tmp_path / found["path"]).name == kept
    assert (tmp_path / found["path"]).parent.parent == tmp_path / "work" / "uploads"
    assert found["audio"] is None


def test_upload_limit(page, tmp_path, monkeypatch):
    monkeypatch.setattr(web, "UPLOAD_LIMIT", 10)
    assert page.post("/api/upload?name=a.wav", raw=b"x" * 11).status == 413
    assert not list((tmp_path / "work").rglob("a.wav*"))


def test_waveform(page, audio):
    found = page.json(f"/api/audio?path={quote(audio)}")
    assert found["duration_s"] == 2 and .25 < max(found["peaks"]) <= .31
    assert page.get("/api/audio?path=stand_in.py").status == 403


# Jobs

def test_transcribe_then_score(page, audio, tmp_path):
    job = page.wait(page.start("transcribe", audio=audio, run="take", engine="basic-pitch",
                               start_s="0.5", end_s=1.5, score={"key": "D minor"}))
    assert job["state"] == "done" and job["run"] == "take" and job["pass"] == "pass-001"
    assert any("half way" in line for line in job["log"])
    assert {"performance.json", "performance.mid"} == {f["name"] for f in job["files"]}
    assert (tmp_path / "runs/take/excerpt.wav").is_file()
    detail = page.json("/api/runs/take/pass-001")
    assert detail["settings"]["score"] == {"key": "D minor"}
    assert detail["settings"]["form"]["audio"] == audio
    assert len(detail["rows"]) == 16 and detail["tracks"][0]["part"] == "Piano"

    job = page.wait(page.start("score", performance="runs/take/pass-001/performance.json",
                               qpm="120", key="D minor", layout="piano", title="-Tune", quantizer="legacy"))
    assert job["state"] == "done" and not job["warning"]
    assert {"score.musicxml", "score.mid", "events.csv", "score.json", "report.md"} == {
        f["name"] for f in job["files"]}
    saved = json.loads((tmp_path / job["folder"] / "score.json").read_text())
    assert saved["options"]["quantizer"] == "legacy"
    assert saved["title"] == "-Tune" and saved["options"]["layout"] == "piano"


def test_failed_run_is_listed_and_can_be_repeated(page, audio):
    job = page.wait(page.start("transcribe", audio=audio, run="broken", engine="basic-pitch"))
    assert job["state"] == "failed" and "model broke" in job["error"] and job["exit"] == 2
    (run,) = page.json("/api/runs")["runs"]
    assert run["incomplete"] and run["settings"]["form"]["audio"] == audio
    again = page.post("/api/transcribe", dict(audio=audio, run="broken", engine="basic-pitch"))
    assert again.status == 409 and again.data["suggestion"] == "broken-2"


def test_failed_pdf_is_a_finished_score(page, tmp_path):
    plant(tmp_path, notes=[(i / 2, i / 2 + .5, 60 + i % 5) for i in range(16)])
    page.post("/api/settings", {"musescore": sys.executable})
    job = page.wait(page.start("score", performance="runs/take/pass-001/performance.json",
                               engrave="pdf"))
    assert job["state"] == "done" and "PDF export failed" in job["warning"]
    assert "score.musicxml" in {f["name"] for f in job["files"]}


def test_queue_cancel_and_side_jobs(page, audio, tmp_path):
    slow = page.start("transcribe", audio=audio, run="slow-1", engine="basic-pitch")
    page.wait(slow, "running")
    second = page.start("transcribe", audio=audio, run="slow-2", engine="basic-pitch")
    assert page.json(f"/api/jobs/{second}")["state"] == "queued"
    taken = page.post("/api/transcribe", dict(audio=audio, run="slow-2", engine="basic-pitch"))
    assert taken.status == 409 and taken.data["suggestion"] == "slow-3"
    # Scoring does not wait for a transcription.
    plant(tmp_path, notes=[(i / 2, i / 2 + .5, 60 + i % 5) for i in range(16)])
    side = page.start("score", performance="runs/take/pass-001/performance.json")
    assert page.wait(side)["state"] == "done"
    for _ in range(500):
        if page.json(f"/api/jobs/{slow}")["stage"] == "transcribing":
            break
        time.sleep(.02)
    else:
        raise AssertionError("never reached the engine")
    assert next(r for r in page.json("/api/runs")["runs"] if r["name"] == "slow-1")["running"]
    assert page.post(f"/api/jobs/{second}/cancel").data["state"] == "cancelled"
    page.post(f"/api/jobs/{slow}/cancel")
    assert page.wait(slow)["state"] == "cancelled"
    assert (tmp_path / "runs/slow-1").is_dir() and not (tmp_path / "runs/slow-2").exists()
    assert page.post(f"/api/jobs/{slow}/cancel").status == 409
    assert page.post("/api/jobs/none/cancel").status == page.get("/api/jobs/none").status == 404


@pytest.mark.skipif(os.name == "nt", reason="reads the POSIX process table")
def test_cancel_ends_helper_processes(tmp_path):
    script = tmp_path / "parent.py"
    script.write_text("import subprocess, sys, time\n"
                      "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                      "open('child', 'w').write(str(child.pid)); time.sleep(60)\n")
    from scoreflow.web.jobs import Jobs
    jobs = Jobs(tmp_path, [sys.executable, str(script)])
    job = jobs.start("transcribe", [], run="x")
    pid = tmp_path / "child"
    for _ in range(500):
        if pid.exists() and pid.read_text():
            break
        time.sleep(.02)
    jobs.close()
    assert job.state == "cancelled"
    for _ in range(100):
        stat = Path(f"/proc/{pid.read_text()}/stat")
        if not stat.exists() or stat.read_text().split()[2] == "Z":
            break
        time.sleep(.02)
    else:
        raise AssertionError("helper still running")


def test_jobs_survive_a_restart(tmp_path):
    from scoreflow.web.jobs import Jobs
    script = tmp_path / "quick.py"
    script.write_text("print('hello')")
    jobs = Jobs(tmp_path, [sys.executable, str(script)])
    job = jobs.start("score", [])
    for _ in range(500):
        if job.state == "done":
            break
        time.sleep(.02)
    jobs.close()
    path = tmp_path / "work/web/jobs.json"
    saved = json.loads(path.read_text())
    saved["jobs"].append(dict(saved["jobs"][0], id="lost", state="running"))
    path.write_text(json.dumps(saved))
    again = Jobs(tmp_path, [])
    states = {j["id"]: j["state"] for j in again.list()}
    again.close()
    assert states == {job.id: "done", "lost": "interrupted"}
    path.write_text("{")
    damaged = Jobs(tmp_path, [])
    assert damaged.list() == []
    damaged.close()


def test_measuring_jobs(page, tmp_path):
    a, b = (plant(tmp_path, name, sha256="x") / "performance.json" for name in "ab")
    labels = page.post("/api/upload?name=labels.csv",
                       raw=b"time_s,pitch,duration_s,part\n0,60,1,Piano\n1,64,1,Piano\n").data["path"]
    job = page.wait(page.start("evaluate", prediction=str(a), truth=labels, group_by="part"))
    assert job["state"] == "done" and job["path"].endswith("evaluation.md")
    job = page.wait(page.start("benchmark", first=str(a), second=str(b), truth=labels))
    assert job["state"] == "done" and job["path"].endswith("benchmark.json")
    score = page.wait(page.start("score", performance=str(a)))["folder"] + "/score.musicxml"
    job = page.wait(page.start("compare-scores", scores=[score], truth=score))
    assert job["state"] == "done" and job["path"].endswith("scores.md")
    outputs = page.json("/api/outputs")["outputs"]
    assert {o["kind"] for o in outputs} == {"evaluation", "benchmark", "scores"}


def test_convert(page, audio, tmp_path, monkeypatch):
    script = tmp_path / "ffmpeg.py"
    script.write_text("import shutil, sys\nshutil.copy(sys.argv[sys.argv.index('-i') + 1], sys.argv[-1])")
    monkeypatch.setattr(web.commands, "find_ffmpeg", lambda: [sys.executable, str(script)])
    job = page.wait(page.start("convert", audio=audio))
    assert job["state"] == "done" and (tmp_path / job["path"]).is_file()
    assert job["path"] != audio and job["path"].startswith("work/uploads/")
    monkeypatch.setattr(web.commands, "find_ffmpeg", lambda: None)
    assert page.post("/api/convert", {"audio": audio}).status == 400


# Forms

@pytest.mark.parametrize("change, message", [
    ({"run": "a/b"}, "name"), ({"run": ".."}, "name"), ({"run": "a."}, "name"), ({"run": ""}, "name"),
    ({"engine": "magic"}, "engine"), ({"audio": "stand_in.py"}, "outside"),
    ({"start_s": "x"}, "number"), ({"start_s": "nan"}, "number"), ({"device": "tpu"}, "device"),
    ({"separation": "stems"}, "stems folder"), ({"separation": "studio"}, "Studio"),
    ({"engine": "rubato"}, "Setup"), ({"engine": "dettato"}, "Setup")])
def test_bad_transcribe_forms(page, audio, change, message):
    response = page.post("/api/transcribe", dict(audio=audio, run="x", engine="basic-pitch") | change)
    assert response.status in (400, 403) and message.lower() in response.data["error"].lower()
    assert page.json("/api/jobs")["jobs"] == []


@pytest.mark.parametrize("change", [
    {"qpm": "fast"}, {"meter": "5/4"}, {"key": "H major"}, {"grid": "1/5"}, {"quantizer": "x"}, {"layout": "x"},
    {"tempo": "x"}, {"pickup_q": "x"}, {"beats": "/etc/passwd"}, {"title": 5}])
def test_bad_score_forms(page, tmp_path, change):
    plant(tmp_path)
    form = {"performance": "runs/take/pass-001/performance.json"} | change
    assert page.post("/api/score", form).status in (400, 403)


def test_preview_shows_the_command_and_starts_nothing(page, audio):
    found = page.post("/api/transcribe", dict(audio=audio, run="x", engine="basic-pitch",
                                              preview=True)).data
    assert found["command"].startswith("python -m scoreflow transcribe")
    assert "--engine=basic-pitch" in found["command"] and page.json("/api/jobs")["jobs"] == []


def test_settings_are_checked_and_kept(page, tmp_path):
    models = tmp_path / "models"
    models.mkdir()
    saved = page.post("/api/settings", {"models_dir": str(models), "worker": sys.executable}).data
    assert saved["models_dir"] == str(models) and page.json("/api/settings") == saved
    state = page.json("/api/state")["engines"]
    assert state["rubato"]["ready"] is False and "rubato.ckpt" in state["rubato"]["reason"]
    (models / "rubato.ckpt").write_bytes(b"x")
    assert page.json("/api/state")["engines"]["rubato"]["ready"] is True
    assert page.post("/api/settings", {"models_dir": str(tmp_path / "none")}).status == 400
    assert page.post("/api/settings", {"worker": str(models)}).status == 400
    assert page.post("/api/settings", {"colour": "red"}).status == 400
    assert page.json("/api/settings") == saved
    assert page.post("/api/settings", {"worker": ""}).data["worker"] == ""


# Interview

READY = {"rubato": True, "dettato": True, "basic-pitch": True}


def test_catalogue_offers_only_what_works():
    found = catalogue()
    assert [k for pair in found["keys"] for k in pair] and {
        k for pair in found["keys"] for k in pair} == set(KEYS)
    assert {m["name"] for m in found["meters"] if not m.get("reason")} == set(METERS)
    blocked = {c["id"] for c in found["instruments"] if c.get("reason")}
    assert blocked == {"drums", "lead-sheet", "chord-chart"}
    assert "vocals" in {c["id"] for c in found["instruments"]} - blocked
    assert [r["id"] for r in found["results"] if r.get("reason")] == ["arrangement"]


@pytest.mark.parametrize("answers, engine, layout", [
    ({"instruments": ["piano"], "contains": "one"}, "rubato", "piano"),
    ({"instruments": ["piano"], "contains": "many"}, "dettato", "parts"),
    ({"instruments": ["piano"], "contains": "unsure"}, "dettato", "parts"),
    ({"instruments": ["violin"], "contains": "one"}, "dettato", "parts"),
    ({"instruments": ["everything"]}, "dettato", "parts"),
    ({"instruments": ["piano", "vocals"]}, "dettato", "parts"),
    ({"instruments": ["piano", "everything"], "contains": "one"}, "dettato", "parts")])
def test_answers_choose_engine(answers, engine, layout):
    found = plan(answers, READY)
    assert (found["engine"], found["score"]["layout"]) == (engine, layout)
    assert found["separation"] == "none"


def test_answers_fall_back_to_what_is_ready():
    solo = {"instruments": ["piano"], "contains": "one"}
    found = plan(solo, READY | {"rubato": False})
    assert found["engine"] == "dettato" and "Rubato" in " ".join(found["notes"])
    found = plan(solo, {"basic-pitch": True})
    assert found["engine"] == "basic-pitch" and found["ready"]
    assert not plan(solo, {})["ready"]


def test_interview_answers_make_a_command(page, audio):
    found = page.post("/api/interview", {"instruments": ["violin"], "contains": "many",
                                         "key": "G major", "meter": "3/4"}).data
    assert found["score"] == {"layout": "parts", "key": "G major", "meter": "3/4"}
    many = {"instruments": ["everything"]}
    for bad in ({"instruments": ["drums"]}, {"instruments": ["piano", "x"]}, {"instruments": []}, {},
                {"instruments": "piano"}, {"instruments": [["piano"]]}, {"instruments": ["piano"]},
                many | {"meter": "5/4"}, many | {"key": "x"}):
        assert page.post("/api/interview", bad).status == 400


def test_rubato_run_through_the_page(page, audio, tmp_path):
    (tmp_path / "rubato.ckpt").write_bytes(b"x")
    page.post("/api/settings", {"models_dir": str(tmp_path), "worker": sys.executable})
    job = page.wait(page.start("transcribe", audio=audio, run="solo", engine="rubato"))
    assert job["state"] == "done", job
    assert "rubato.musicxml" in {f["name"] for f in job["files"]}
    # Python is no MuseScore, so the export must fail with a reason.
    page.post("/api/settings", {"musescore": sys.executable})
    job = page.wait(page.start("engrave", score="runs/solo/pass-001/rubato.musicxml"))
    assert job["state"] == "failed" and "rubato.musicxml" in job["error"]


def test_stopped_conversion_leaves_no_half_file(page, audio, tmp_path, monkeypatch):
    script = tmp_path / "ffmpeg.py"
    script.write_text("import sys, time\nopen(sys.argv[-1], 'w').write('half')\ntime.sleep(60)")
    monkeypatch.setattr(web.commands, "find_ffmpeg", lambda: [sys.executable, str(script)])
    job = page.start("convert", audio=audio)
    for _ in range(500):
        if len(page.json("/api/uploads")["files"]) == 2:
            break
        time.sleep(.02)
    page.post(f"/api/jobs/{job}/cancel")
    assert page.wait(job)["state"] == "cancelled"
    assert [f["path"] for f in page.json("/api/uploads")["files"]] == [audio]


# Unsloth Studio

@pytest.fixture
def studio(page):
    with running() as server:
        page.post("/api/settings", {"studio_url": server.url, "studio_key": KEY})
        yield server


def test_studio_key_never_comes_back(page, studio, audio, tmp_path):
    settings = page.json("/api/settings")
    assert settings["studio_key_saved"] is True and settings["studio_url"] == studio.url
    job = page.wait(page.start("transcribe", audio=audio, run="song", engine="basic-pitch",
                               separation="studio", studio_model=DEMUCS, keep_stems="vocals"))
    assert job["state"] == "done", job
    for path in ("/api/settings", "/api/state", "/api/studio", "/api/jobs", "/api/runs"):
        assert KEY.encode() not in page.get(path).body
    assert KEY not in (tmp_path / "work/web/jobs.json").read_text()
    if os.name != "nt":
        assert (tmp_path / "work/web/settings.json").stat().st_mode & 0o077 == 0
    # Saving other settings keeps the key, and an empty key forgets it.
    assert page.post("/api/settings", {"device": "cpu"}).data["studio_key_saved"] is True
    assert KEY.encode() not in page.post("/api/settings", {"device": "cpu"}).body
    assert page.post("/api/settings", {"studio_key": ""}).data["studio_key_saved"] is False
    assert "API key" in page.json("/api/studio")["reason"]


def test_page_lists_studio_models(page, studio):
    found = page.json("/api/studio")
    assert found["ready"] and [m["id"] for m in found["models"]] == [DEMUCS, ROFORMER]
    page.post("/api/settings", {"studio_url": "http://127.0.0.1:9"})
    found = page.json("/api/studio")
    assert not found["ready"] and "not answering" in found["reason"]
    assert page.post("/api/settings", {"studio_url": "file:///x"}).status == 400
    assert page.post("/api/settings", {"studio_key": "a\nb"}).status == 400


def test_studio_stage_and_cancel(page, studio, audio, tmp_path):
    studio.hold = threading.Event()
    job = page.start("transcribe", audio=audio, run="song", engine="basic-pitch",
                     separation="studio", studio_model=DEMUCS)
    for _ in range(1000):
        if studio.called("/audio/run"):
            break
        time.sleep(.02)
    assert page.json(f"/api/jobs/{job}")["stage"] == "separating"
    page.post(f"/api/jobs/{job}/cancel")
    assert page.wait(job)["state"] == "cancelled" and not (tmp_path / "runs/song").exists()
    studio.hold.set()


def test_studio_error_leaves_out_the_progress(page, studio, audio):
    studio.load_error = "Not enough GPU memory"
    job = page.wait(page.start("transcribe", audio=audio, run="song", engine="basic-pitch",
                               separation="studio", studio_model=DEMUCS))
    assert job["state"] == "failed" and "Not enough GPU memory" in job["error"]
    assert "Loading" not in job["error"]


def test_ticked_instruments_choose_the_stems():
    studio = {"separate": "studio", "studio_model": DEMUCS}
    ask = {"instruments": ["vocals"], "contains": "many"}
    found = plan(ask, READY)
    assert found["separation"] == "none" and "separate" in " ".join(found["notes"]).lower()
    found = plan(ask | studio, READY)
    assert (found["separation"], found["studio_model"], found["keep_stems"]) == (
        "studio", DEMUCS, "vocals")
    assert not plan(ask | studio | {"keep": "all"}, READY)["keep_stems"]
    # Four-stem models put the piano in "other", and two-stem models in "instrumental".
    found = plan({"instruments": ["vocals", "piano", "bass-guitar"]} | studio, READY)
    assert found["keep_stems"] == "vocals,piano/other/instrumental,bass/instrumental"
    assert {"vocal", "piano", "bass"} <= set(found["words"])
    assert not plan({"instruments": ["vocals", "everything"]} | studio, READY)["keep_stems"]
    with pytest.raises(ValueError, match="model"):
        plan(ask | {"separate": "studio"}, READY)


def test_solo_recording_is_named_and_never_separated():
    ask = {"instruments": ["vocals"], "contains": "one", "separate": "studio",
           "studio_model": "x"}
    found = plan(ask, {"basic-pitch": True})
    assert found["separation"] == "none" and found["part_name"] == "Vocals"
    assert not plan(ask, READY)["part_name"]


def test_phase8_score_options_and_refine_command_preview(page, audio, tmp_path):
    folder = plant(tmp_path, "song")
    perf = f"runs/song/pass-001/performance.json"
    res = page.post("/api/score", {
        "performance": perf, "piano_mode": "balanced", "chords": True, "pedal": True, "preview": True,
    })
    assert res.status == 200
    cmd = res.data["command"]
    assert "--piano-mode=balanced" in cmd
    assert "--chords" in cmd
    assert "--pedal" in cmd

    # Reject unknown piano_mode
    bad = page.post("/api/score", {"performance": perf, "piano_mode": "magic", "preview": True})
    assert bad.status == 400

    # Refine preview builds CLI command cleanly
    ref = page.post("/api/refine", {
        "audio": audio, "performance": perf, "qpm": "120", "piano_mode": "balanced",
        "chords": True, "preview": True,
    })
    assert ref.status == 200
    assert "refine" in ref.data["command"] and "--piano-mode=balanced" in ref.data["command"]


def test_phase8_manual_note_edits_preserve_original_pass(page, tmp_path):
    folder = plant(tmp_path, "piece", notes=[(0.0, 0.5, 60), (0.5, 1.0, 64), (1.0, 1.5, 67)])
    orig_bytes = (folder / "performance.json").read_bytes()

    # Auth required on /edit
    assert page.post("/api/runs/piece/pass-001/edit", {"edits": [{"id": 0, "pitch": 62}]},
                     X_SF_Token="wrong").status == 403

    # Invalid pitch rejected
    assert page.post("/api/runs/piece/pass-001/edit", {"edits": [{"id": 0, "pitch": 200}]}).status == 400

    # Valid edit + delete + addition creates immutable pass-002 without touching pass-001
    res = page.post("/api/runs/piece/pass-001/edit", {
        "edits": [
            {"id": 0, "pitch": 62, "start_s": 0.0, "end_s": 0.45},
            {"id": 2, "delete": True},
        ],
        "add": [{"pitch": 72, "start_s": 1.5, "end_s": 2.0, "velocity": 90}],
    })
    assert res.status == 200, res.data
    assert res.data["pass_name"] == "pass-002"
    assert res.data["edits_applied"] == 3
    assert (folder / "performance.json").read_bytes() == orig_bytes  # original untouched

    detail = page.json("/api/runs/piece/pass-002")
    pitches = [r[4] for r in detail["rows"]]
    assert pitches == [62, 64, 72]
    # Per-note confidence is present as 7th column
    assert all(len(r) == 7 and 0.0 <= r[6] <= 1.0 for r in detail["rows"])
    assert detail["info"]["edited_from"] == "pass-001"
