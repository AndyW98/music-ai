"""The local web server: access, file safety, discovery and diagnostics. Offline."""

from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import os
import socket
import threading
from urllib.parse import quote

import pytest

from scoreflow.__main__ import main
from scoreflow.web import server as web


class Client:
    def __init__(self, server):
        self.server, self.port = server, server.server_address[1]
        self.cookie = f"{server.cookie}={server.token}"

    def get(self, path, cookie=True, **headers):
        headers = {name.replace("_", "-"): value for name, value in headers.items()}
        if cookie:
            headers["Cookie"] = self.cookie if cookie is True else cookie
        connection = HTTPConnection("127.0.0.1", self.port, timeout=60)
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        response.body = response.read()
        connection.close()
        return response

    def json(self, path):
        response = self.get(path)
        assert response.status == 200, response.body
        return json.loads(response.body)

    def file(self, path, **headers):
        return self.get(f"/api/file?path={quote(str(path))}", **headers)


@pytest.fixture
def client(tmp_path):
    server = web.create_server(tmp_path, port=0)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
    thread.start()
    yield Client(server)
    server.shutdown()
    server.server_close()
    thread.join()


def plant(root, name="take", notes=((0, 1, 60), (1, 2, 64)), **extra):
    folder = root / "runs" / name / "pass-001"
    folder.mkdir(parents=True)
    rows = [dict(id=i, track=0, part="Piano", is_drum=False, start_s=a, end_s=b, pitch=p,
                 velocity=80) for i, (a, b, p) in enumerate(notes)]
    data = dict(engine="dettato", device="cpu", duration_s=2., source="take.wav", notes=rows)
    (folder / "performance.json").write_text(json.dumps(data | extra), encoding="utf-8")
    return folder


# Access

@pytest.mark.parametrize("path", ["/", "/app.js", "/api/state", "/api/runs", "/api/doctor",
                                  "/api/file?path=runs/a"])
def test_everything_needs_the_token(client, path):
    assert client.get(path, cookie=False).status == 403
    assert client.get(path, cookie=f"{client.server.cookie}=wrong").status == 403


def test_printed_link_sets_cookie_and_hides_token(client):
    response = client.get(f"/?token={client.server.token}", cookie=False)
    assert response.status == 303 and response.getheader("Location") == "/"
    cookie = response.getheader("Set-Cookie")
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert client.get("/", cookie=cookie.split(";")[0]).status == 200


def test_wrong_token_link_explains_what_to_do(client):
    response = client.get("/?token=nope", cookie=False)
    assert response.status == 403 and not response.getheader("Set-Cookie")
    assert b"printed" in response.body


def test_foreign_host_header_refused(client):
    assert client.get("/api/state", Host=f"evil.example:{client.port}").status == 403
    assert client.get("/api/state", Host=f"localhost:{client.port}").status == 200


def test_responses_are_not_cached_or_sniffed(client):
    for path in ("/", "/api/state"):
        response = client.get(path)
        assert response.getheader("Cache-Control") == "no-store"
        assert response.getheader("X-Content-Type-Options") == "nosniff"
    assert "default-src 'self'" in client.get("/").getheader("Content-Security-Policy")


def test_page_uses_no_outside_resources(client):
    for path in ("/", "/app.css", "/app.js"):
        response = client.get(path)
        assert response.status == 200
        assert b"https://" not in response.body
    assert client.get("/server.py").status == client.get("/../server.py").status == 404


def test_other_hosts_need_consent(tmp_path):
    with pytest.raises(ValueError, match="--allow-remote"):
        web.create_server(tmp_path, host="192.0.2.1", port=0)
    with pytest.raises(ValueError, match="own address"):
        web.create_server(tmp_path, host="0.0.0.0", port=0, allow_remote=True)


def test_busy_port_moves_to_the_next(tmp_path):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        if port > 65000:
            pytest.skip("no room above this port")
        with web.create_server(tmp_path, port=port) as server:
            assert server.server_address[1] > port


# Files

def test_artifact_in_a_run_is_served(client, tmp_path):
    path = plant(tmp_path) / "performance.json"
    response = client.file("runs/take/pass-001/performance.json")
    assert response.status == 200 and response.body == path.read_bytes()
    assert client.file(path).body == path.read_bytes()


@pytest.mark.parametrize("path", ["runs/../secret.txt", "secret.txt", ".git/config",
                                  "work/web/settings.json", "runs", "../outside.txt"])
def test_other_paths_refused(client, tmp_path, path):
    (tmp_path / "runs").mkdir()
    for name in ("secret.txt", ".git/config", "work/web/settings.json"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("private")
    response = client.file(path)
    assert response.status in (403, 404) and b"private" not in response.body
    assert path == "runs" or response.status == 403


def test_absolute_path_outside_refused(client, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside") / "x.txt"
    outside.write_text("private")
    assert client.file(outside).status == 403
    assert client.file(outside.with_name("missing.txt")).status == 403


def test_link_out_of_a_run_refused(client, tmp_path, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside") / "x.txt"
    outside.write_text("private")
    try:
        os.symlink(outside, plant(tmp_path) / "x.txt")
    except OSError:
        pytest.skip("symbolic links unavailable")
    assert client.file("runs/take/pass-001/x.txt").status == 403


def test_bad_paths_are_client_errors(client):
    assert client.get("/api/file").status == 400
    assert client.get("/api/file?path=runs/a%00b").status == 400
    assert client.file("runs/missing.txt").status == 404


def test_allowed_folder(tmp_path, tmp_path_factory):
    extra = tmp_path_factory.mktemp("music")
    (extra / "take.wav").write_bytes(b"RIFF")
    server = web.create_server(tmp_path, port=0, allow_dirs=[extra])
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
    thread.start()
    try:
        assert Client(server).file(extra / "take.wav").body == b"RIFF"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    with pytest.raises(ValueError, match="--allow-dir"):
        web.create_server(tmp_path, port=0, allow_dirs=[extra / "missing"])


@pytest.mark.parametrize("asked, status, body", [
    ("bytes=2-4", 206, b"234"), ("bytes=7-", 206, b"789"), ("bytes=-3", 206, b"789"),
    ("bytes=5-99", 206, b"56789"), ("bytes=10-", 416, None), ("bytes=-0", 416, None),
    ("bytes=4-2", 200, b"0123456789"), ("bytes=0-1,3-4", 200, b"0123456789"),
    ("lines=1-2", 200, b"0123456789")])
def test_audio_ranges(client, tmp_path, asked, status, body):
    (tmp_path / "runs").mkdir()
    (tmp_path / "runs/a.wav").write_bytes(b"0123456789")
    response = client.file("runs/a.wav", Range=asked)
    assert response.status == status
    if body is not None:
        assert response.body == body
    if status == 206:
        assert response.getheader("Content-Range").endswith("/10")


def test_active_content_is_never_rendered(client, tmp_path):
    (tmp_path / "runs").mkdir()
    for name in ("x.html", "x.svg", "x.bin"):
        (tmp_path / "runs" / name).write_text("<script>alert(1)</script>")
        response = client.file(f"runs/{name}")
        assert response.getheader("Content-Disposition").startswith("attachment")
        assert response.getheader("Content-Type") == "application/octet-stream"


def test_download_keeps_unusual_name(client, tmp_path):
    (tmp_path / "runs").mkdir()
    name = "Prélude 1.pdf"
    (tmp_path / "runs" / name).write_bytes(b"%PDF-")
    shown = client.file(f"runs/{name}")
    assert shown.getheader("Content-Disposition").startswith("inline")
    response = client.get(f"/api/file?path={quote('runs/' + name)}&download=1")
    assert response.getheader("Content-Disposition") == (
        "attachment; filename*=UTF-8''Pr%C3%A9lude%201.pdf")
    # The score page shows the PDF in a frame, which this header would block.
    assert "frame-ancestors" not in (shown.getheader("Content-Security-Policy") or "")


# Discovery

def test_no_runs_yet(client):
    assert client.json("/api/runs") == {"runs": []}


def test_run_with_a_real_score(client, tmp_path, capsys):
    folder = plant(tmp_path, notes=[(i / 2, i / 2 + .5, 60 + i % 5) for i in range(16)])
    assert main(["score", str(folder / "performance.json"), "--qpm", "120", "--key", "C major"]) == 0
    capsys.readouterr()
    (run,) = client.json("/api/runs")["runs"]
    assert run["name"] == "take" and not run["incomplete"]
    (one,) = run["passes"]
    assert (one["name"], one["engine"], one["notes"], one["parts"]) == (
        "pass-001", "dettato", 16, ["Piano"])
    (score,) = one["scores"]
    assert (score["name"], score["qpm"], score["key"], score["pdf"]) == (
        "score-001", 120, "C major", False)
    names = {f["name"]: f["path"] for f in score["files"]}
    assert {"score.musicxml", "score.mid", "events.csv", "score.json", "report.md"} == set(names)
    assert client.file(names["score.musicxml"]).status == 200


def test_unfinished_and_broken_runs_are_listed(client, tmp_path):
    (tmp_path / "runs/stopped").mkdir(parents=True)
    plant(tmp_path, "broken")
    (tmp_path / "runs/broken/pass-001/performance.json").write_text("{")
    plant(tmp_path, "odd", notes=())
    (tmp_path / "runs/odd/pass-001/performance.json").write_text("[]")
    (tmp_path / "runs/note.txt").write_text("not a run")
    runs = {r["name"]: r for r in client.json("/api/runs")["runs"]}
    assert set(runs) == {"stopped", "broken", "odd"}
    assert runs["stopped"]["incomplete"] and runs["stopped"]["passes"] == []
    for name in ("broken", "odd"):
        assert runs[name]["incomplete"] and "performance.json" in runs[name]["passes"][0]["error"]


def test_newest_run_first_and_changes_seen(client, tmp_path):
    for age, name in enumerate(("new", "old")):
        path = plant(tmp_path, name) / "performance.json"
        os.utime(path, (1e9 - age, 1e9 - age))
    assert [r["name"] for r in client.json("/api/runs")["runs"]] == ["new", "old"]
    path = tmp_path / "runs/old/pass-001/performance.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"engine": "basic-pitch"}))
    assert client.json("/api/runs")["runs"][0]["passes"][0]["engine"] == "basic-pitch"


def test_sketch_outlines_pitched_notes(client, tmp_path):
    folder = plant(tmp_path, notes=[(0, 1, 60), (1, 2, 72)])
    data = json.loads((folder / "performance.json").read_text())
    data["notes"].append(dict(data["notes"][0], id=9, is_drum=True, pitch=36))
    (folder / "performance.json").write_text(json.dumps(data))
    sketch = client.json("/api/runs")["runs"][0]["passes"][0]["sketch"]
    assert [p for _, p in sketch] == [60, 72]
    assert sketch[0][0] == 0 and .4 < sketch[1][0] <= .5


# Diagnostics

def test_state(client, tmp_path):
    state = client.json("/api/state")
    assert state["root"] == str(tmp_path.resolve())
    assert set(state["engines"]) == {"basic-pitch", "dettato", "rubato"}


def test_doctor_runs_the_command(client):
    info = client.json("/api/doctor?device=cpu")
    assert info["device"]["selected"] == "cpu" and info["packages"]["numpy"]


def test_doctor_problems_are_results(client, tmp_path):
    info = client.json(f"/api/doctor?device=cpu&models_dir={quote(str(tmp_path / 'none'))}")
    assert info["errors"] == ["Model directory unavailable"]


def test_doctor_is_cached_briefly(client, monkeypatch):
    calls = []

    def run(command, **options):
        calls.append(command)
        return type("Done", (), dict(stdout='{"errors": []}', stderr="", returncode=0))

    monkeypatch.setattr(web.subprocess, "run", run)
    clock = [100.]
    monkeypatch.setattr(web.time, "monotonic", lambda: clock[0])
    for _ in range(2):
        client.json("/api/doctor?device=cpu")
    assert len(calls) == 1
    clock[0] += 31
    client.json("/api/doctor?device=cpu")
    client.json("/api/doctor?device=auto")
    assert len(calls) == 3


def test_doctor_failures_are_explained(client, monkeypatch):
    assert client.get("/api/doctor?device=toaster").status == 400
    monkeypatch.setattr(web.subprocess, "run", lambda *a, **k: type(
        "Done", (), dict(stdout="", stderr="No module named numpy", returncode=1)))
    response = client.get("/api/doctor?device=cpu")
    assert response.status == 500 and b"No module named numpy" in response.body


def test_unknown_address(client):
    response = client.get("/api/nothing")
    assert response.status == 404 and "error" in json.loads(response.body)


# Command

def test_web_command_starts_and_stops(tmp_path, capsys, monkeypatch):
    def stop(self, *args):
        raise KeyboardInterrupt
    opened = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", stop)
    monkeypatch.setattr(web.webbrowser, "open", opened.append)
    assert main(["web", "--no-browser", "--port", "0"]) == 0
    out = capsys.readouterr().out
    assert "http://127.0.0.1:" in out and "?token=" in out and not opened
    assert main(["web", "--port", "0"]) == 0
    assert opened and opened[0] in capsys.readouterr().out
    with pytest.raises(SystemExit) as error:
        main(["web", "--host", "192.0.2.1", "--no-browser"])
    assert error.value.code == 2
