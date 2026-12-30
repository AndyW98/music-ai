"""Local web server: access token, file safety and the read-only API."""

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import re
import secrets
import signal
import socketserver
import subprocess
import sys
import threading
import time
import uuid
from urllib.parse import parse_qs, quote, unquote, urlsplit
import webbrowser

from . import commands
from .audio import describe, peaks
from .. import studio
from .interview import catalogue, plan
from .jobs import Jobs, cli_program, command_environment
from .runs import Runs, list_files
from .store import Store

STATIC = Path(__file__).parent / "static"
KINDS = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8"}
PAGES = {"/" + p.relative_to(STATIC).as_posix(): (p, KINDS[p.suffix])
         for p in STATIC.rglob("*") if p.suffix in KINDS}
PAGE_POLICY = "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
TEXT = "text/plain; charset=utf-8"
# Everything else is a download, so a file can never run script as this site.
INLINE = {".json": "application/json", ".pdf": "application/pdf", ".wav": "audio/wav",
          ".flac": "audio/flac", ".ogg": "audio/ogg", ".mp3": "audio/mpeg", ".md": TEXT,
          ".txt": TEXT, ".csv": TEXT, ".musicxml": TEXT}
LOOPBACK = ("127.0.0.1", "localhost")
PORTS_TO_TRY = 20
UPLOAD_LIMIT = 2 << 30
FORM_LIMIT = 1 << 16
DOCTOR_CACHE_S = 30
DOCTOR_TIMEOUT_S = 180
LOCKED = ("This page needs the link printed by the Scoreflow server. Open that link again. "
          "If you no longer have it, stop the server and start it again.")


class Problem(Exception):
    def __init__(self, status, message, **details):
        super().__init__(message)
        self.status, self.details = status, details


def safe_name(name):
    """A file name that every system accepts, without any folder part."""
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", re.split(r"[\\/]", name)[-1]).rstrip(". ")[-150:]
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", name):
        name = "_" + name
    return name.lstrip(". ") or "file"


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows this option would let two servers share one port.
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        # Skip HTTPServer's reverse name lookup, which can take seconds.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def prepare(self, root, allow_dirs, program):
        self.root = root.resolve()
        self.token = secrets.token_urlsafe(24)
        # Browsers share cookies between ports, so name the port.
        self.cookie = f"scoreflow_{self.server_port}"
        self.hosts = {f"{name}:{self.server_port}" for name in (*LOOPBACK, self.server_name)}
        self.folders = [self.root / "runs", self.root / "outputs", self.root / "work" / "uploads",
                        *(Path(os.path.abspath(d)) for d in allow_dirs)]
        self.runs = Runs(self.root)
        self.settings = Store(self.root / "work" / "web" / "settings.json")
        self.run_settings = Store(self.root / "work" / "web" / "runs.json")
        self.jobs, self.start_lock = Jobs(self.root, program), threading.Lock()
        self.doctor_lock, self.doctor_results = threading.Lock(), {}

    def server_close(self):
        super().server_close()
        if hasattr(self, "jobs"):
            self.jobs.close()

    @property
    def url(self):
        return f"http://{self.server_name}:{self.server_port}/?token={self.token}"

    def artifact(self, text):
        """The file for a requested path, or a Problem when it is not ours to serve."""
        if not text or "\0" in text:
            raise Problem(400, "Pass a file path")
        path = Path(os.path.abspath(self.root / text))
        # Check the spelling first, so that no outside path is even looked up.
        inside = lambda p, parents: any(p.is_relative_to(parent) for parent in parents)
        resolved = [folder.resolve() for folder in self.folders]
        if not inside(path, [*self.folders, *resolved]) or not inside(path.resolve(), resolved):
            raise Problem(403, "This file is outside the folders the page may open")
        if not path.is_file():
            raise Problem(404, "No such file")
        return path.resolve()

    def doctor(self, device, models_dir, probe_pdf):
        if device not in ("auto", "cpu", "cuda"):
            raise Problem(400, "Device must be auto, cpu or cuda")
        command = [sys.executable, "-m", "scoreflow", "doctor", "--device", device]
        if models_dir:
            command += [f"--models-dir={models_dir}"]
        for name in ("worker", "musescore"):
            if self.settings.data.get(name):
                command += [f"--{name}={self.settings.data[name]}"]
        if probe_pdf:
            command += ["--probe-pdf"]
        with self.doctor_lock:
            known = self.doctor_results.get(tuple(command))
            if known and time.monotonic() - known[0] < DOCTOR_CACHE_S:
                return known[1]
            try:
                done = subprocess.run(command, cwd=self.root, env=command_environment(),
                                      capture_output=True,
                                      stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
                                      errors="replace", timeout=DOCTOR_TIMEOUT_S)
                # Exit 2 with JSON means that the check worked and found problems.
                info = json.loads(done.stdout)
            except subprocess.TimeoutExpired as exc:
                raise Problem(500, f"The check took over {DOCTOR_TIMEOUT_S} s") from exc
            except ValueError as exc:
                raise Problem(500, f"The check failed. {done.stderr.strip()[-500:]}") from exc
            self.doctor_results[tuple(command)] = time.monotonic(), info
            return info

    def state(self):
        def installed(package):
            try:
                return metadata.version(package)
            except metadata.PackageNotFoundError:
                return None
        settings, engines = self.settings.data, {}
        for name in ("basic-pitch", "dettato"):
            reason = None if installed(name) else f"{name} is not installed for this Python"
            if name == "dettato" and not reason and not settings.get("models_dir"):
                reason = "Set the models folder for dettato in Setup"
            engines[name] = dict(version=installed(name), ready=not reason, reason=reason)
        reason = commands.rubato_problem(settings)
        engines["rubato"] = dict(version=None, ready=not reason, reason=reason)
        return dict(root=str(self.root), python=platform.python_version(),
                    interpreter=sys.executable, folders=[str(f) for f in self.folders],
                    engines=engines, ffmpeg=bool(commands.find_ffmpeg()))

    def shown_settings(self):
        """The settings without Studio's API key, which never goes back to the page."""
        found = {k: v for k, v in self.settings.data.items() if k != "studio_key"}
        return found | {"studio_key_saved": bool(self.settings.data.get("studio_key"))}

    def studio(self):
        settings = self.settings.data
        return studio.describe(settings.get("studio_url"),
                               settings.get("studio_key") or os.environ.get(studio.KEY))

    def find(self, value):
        if not isinstance(value, str):
            raise Problem(400, "Choose a file")
        return self.artifact(value)

    def relative(self, path):
        return path.relative_to(self.root).as_posix() if path.is_relative_to(self.root) else str(path)

    def list_runs(self):
        saved, active = self.run_settings.data, self.jobs.active_runs()
        return [run | dict(settings=saved.get(run["name"]), running=run["name"] in active)
                for run in self.runs.list()]

    def run_detail(self, name, number):
        folder = self.root / "runs" / name / number
        if not re.fullmatch(commands.RUN_NAME, name) or not re.fullmatch(r"pass-\d+", number) \
                or not folder.is_dir():
            raise Problem(404, "No such run")
        return self.runs.detail(folder) | dict(run=name, settings=self.run_settings.data.get(name))

    def edit_pass(self, name, number, form):
        """Apply manual note corrections into a brand new immutable pass-NNN folder."""
        run_dir = self.root / "runs" / name
        src_dir = run_dir / number
        if not re.fullmatch(commands.RUN_NAME, name) or not re.fullmatch(r"pass-\d+", number) \
                or not (src_dir / "performance.json").is_file():
            raise Problem(404, "No such run")
        edits = form.get("edits")
        additions = form.get("add") or []
        if not isinstance(edits, list) or not isinstance(additions, list):
            raise Problem(400, "Pass lists for edits and add")
        if not edits and not additions:
            raise Problem(400, "Provide at least one edit or note to add")
        data = json.loads((src_dir / "performance.json").read_text(encoding="utf-8"))
        notes = [dict(n) for n in data.get("notes", [])]
        by_id = {int(n["id"]): n for n in notes}
        deleted = set()
        applied = 0
        for item in edits:
            if not isinstance(item, dict) or "id" not in item:
                raise Problem(400, "Each edit must include a note id")
            try:
                nid = int(item["id"])
            except (TypeError, ValueError) as exc:
                raise Problem(400, "Note id must be an integer") from exc
            if nid not in by_id:
                raise Problem(404, f"Unknown note id {nid}")
            if item.get("delete") is True:
                deleted.add(nid)
                applied += 1
                continue
            target = by_id[nid]
            for field, lo, hi, cast in (
                ("pitch", 0, 127, int),
                ("velocity", 1, 127, int),
            ):
                if field in item and item[field] is not None:
                    try:
                        val = cast(item[field])
                    except (TypeError, ValueError) as exc:
                        raise Problem(400, f"{field} must be a number") from exc
                    if not (lo <= val <= hi):
                        raise Problem(400, f"{field} must be between {lo} and {hi}")
                    target[field] = val
            start_s = target["start_s"]
            end_s = target["end_s"]
            if "start_s" in item and item["start_s"] is not None:
                try:
                    start_s = float(item["start_s"])
                except (TypeError, ValueError) as exc:
                    raise Problem(400, "start_s must be a number") from exc
            if "end_s" in item and item["end_s"] is not None:
                try:
                    end_s = float(item["end_s"])
                except (TypeError, ValueError) as exc:
                    raise Problem(400, "end_s must be a number") from exc
            if not (start_s >= 0 and end_s > start_s):
                raise Problem(400, "Note end must be greater than start (>= 0)")
            target["start_s"] = round(start_s, 4)
            target["end_s"] = round(end_s, 4)
            target["confidence"] = 1.0  # user-verified note
            applied += 1

        kept = [n for n in notes if int(n["id"]) not in deleted]
        next_id = max((int(n["id"]) for n in notes), default=0) + 1
        default_part = notes[0]["part"] if notes else "Piano"
        default_track = notes[0]["track"] if notes else 0
        for item in additions:
            if not isinstance(item, dict):
                raise Problem(400, "Each added note must be an object")
            try:
                pitch = int(item["pitch"])
                start_s = float(item["start_s"])
                end_s = float(item["end_s"])
                velocity = int(item.get("velocity", 80))
                track = int(item.get("track", default_track))
            except (KeyError, TypeError, ValueError) as exc:
                raise Problem(400, "Added note needs pitch, start_s and end_s") from exc
            if not (0 <= pitch <= 127 and 1 <= velocity <= 127 and start_s >= 0 and end_s > start_s):
                raise Problem(400, "Added note values out of range")
            part = str(item.get("part") or default_part)[:100]
            kept.append({
                "id": next_id,
                "track": track,
                "part": part,
                "is_drum": bool(item.get("is_drum", False)),
                "start_s": round(start_s, 4),
                "end_s": round(end_s, 4),
                "pitch": pitch,
                "velocity": velocity,
                "confidence": 1.0,
            })
            next_id += 1
            applied += 1

        kept.sort(key=lambda n: (n["start_s"], n["pitch"], n["id"]))
        with self.start_lock:
            existing = sorted(
                int(p.name.split("-")[1])
                for p in run_dir.iterdir()
                if p.is_dir() and re.fullmatch(r"pass-\d+", p.name)
            )
            new_pass = f"pass-{(existing[-1] if existing else 0) + 1:03d}"
            dst_dir = run_dir / new_pass
            dst_dir.mkdir(parents=True, exist_ok=False)
            new_data = dict(data)
            new_data["notes"] = kept
            info = dict(data.get("info") if isinstance(data.get("info"), dict) else {})
            info["edited_from"] = number
            info["manual_edits"] = applied
            new_data["info"] = info
            (dst_dir / "performance.json").write_text(
                json.dumps(new_data, indent=2), encoding="utf-8"
            )
        return dict(run=name, pass_name=new_pass, edited_from=number, edits_applied=applied,
                    notes=len(kept), path=self.relative(dst_dir / "performance.json"))

    def free_name(self, name, taken):
        """The next name that no folder or waiting job uses."""
        base, _, tail = name.rpartition("-")
        base, number = (base, int(tail)) if base and re.fullmatch(r"\d{1,6}", tail) else (name, 1)
        while (new := f"{base}-{(number := number + 1)}") in taken or (self.root / "runs" / new).exists():
            pass
        return new

    def start(self, kind, form):
        argv = commands.BUILD[kind](form, self.find, self.settings.data)
        if form.get("preview") is True:
            return {"command": commands.display(argv)}
        form = {k: v for k, v in form.items() if k != "preview"}
        if kind != "transcribe":
            return {"id": self.jobs.start(kind, argv, form=form).id}
        choices = form.get("score") if isinstance(form.get("score"), dict) else {}
        choices = {k: v for k, v in commands.score_options(choices).items() if v}
        run = commands.text(form, "run")
        with self.start_lock:
            taken = self.jobs.active_runs()
            if run in taken or (self.root / "runs" / run).exists():
                raise Problem(409, f"A run named {run} already exists",
                              suggestion=self.free_name(run, taken))
            words = form.get("words") if isinstance(form.get("words"), list) else []
            self.run_settings.update(**{run: dict(form=form, score=choices, words=words)})
            key = self.settings.data.get("studio_key")
            hidden = {studio.KEY: key} if key and form.get("studio_model") else None
            return {"id": self.jobs.start(kind, argv, run=run, form=form, secrets=hidden).id}

    def convert(self, form):
        source = self.find(form.get("audio"))
        folder = self.root / "work" / "uploads" / uuid.uuid4().hex
        target = folder / f"{safe_name(source.stem)}.wav"
        program, argv = commands.convert(source, target)
        folder.mkdir(parents=True)
        return {"id": self.jobs.start("convert", argv, program=program, form=form,
                                      target=self.relative(target)).id}

    def job_view(self, job):
        found = self.jobs.view(job)
        if job.path and (self.root / job.path).is_file():
            folder = (self.root / job.path).parent
            found["folder"] = self.relative(folder)
            if job.kind != "convert" and folder.is_relative_to(self.root):
                found["files"] = list_files(folder, self.root)
            if job.kind == "transcribe":
                found["pass"] = folder.name
        return found

    def job(self, name):
        job = self.jobs.jobs.get(name)
        if not job:
            raise Problem(404, "No such job")
        return job


def byte_range(header, size):
    """(first, last) for one valid byte range, None to send the whole file."""
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header or "")
    if not match or not any(match.groups()):
        return None
    first, last = match.groups()
    if not first:
        first, last = max(0, size - int(last)), size - 1
    else:
        first, last = int(first), min(int(last or size - 1), size - 1)
        if match[2] and int(match[2]) < first:
            return None
    if first >= size:
        raise Problem(416, "Range starts after the end of the file")
    return first, last


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60
    started = False

    def log_message(self, *args):
        pass  # request lines can hold the token

    def begin(self, status, kind, size, **headers):
        self.started = True
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()

    def reply(self, body, kind="application/json", status=200, **headers):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.begin(status, kind, len(body), **headers)
        self.wfile.write(body)

    def allowed(self):
        for pair in self.headers.get("Cookie", "").split(";"):
            name, _, value = pair.strip().partition("=")
            if name == self.server.cookie:
                return secrets.compare_digest(value.encode(), self.server.token.encode())
        return False

    def do_GET(self):
        self.guard(self.answer)

    def do_POST(self):
        self.guard(self.change)

    def guard(self, action):
        self.started = False
        try:
            action()
        except Problem as exc:
            self.reply({"error": str(exc)} | exc.details, status=exc.status)
        except commands.Invalid as exc:
            self.reply({"error": str(exc)}, status=400)
        except (ConnectionError, TimeoutError):
            self.close_connection = True  # the browser went away
        except Exception as exc:  # keep serving, and tell the page
            self.close_connection = True
            print(f"Scoreflow web error ({type(exc).__name__}: {exc})", file=sys.stderr)
            if not self.started:
                self.reply({"error": f"Server error ({type(exc).__name__}: {exc})"}, status=500)

    def body(self, limit):
        length = self.headers.get("Content-Length", "")
        if not length.isdecimal():
            self.close_connection = True
            raise Problem(400, "Missing content length")
        if int(length) > limit:
            self.close_connection = True
            raise Problem(413, f"This is larger than the limit of {limit:,} bytes")
        return int(length)

    def change(self):
        """Every request that starts or saves something."""
        self.close_connection = True  # an error may leave part of the body unread
        if self.headers.get("Host", "").lower() not in self.server.hosts:
            raise Problem(403, "Unexpected host name")
        sent = self.headers.get("X-SF-Token", "").encode()
        if not self.allowed() or not secrets.compare_digest(sent, self.server.token.encode()):
            raise Problem(403, LOCKED)
        address = urlsplit(self.path)
        if address.path == "/api/upload":
            query = parse_qs(address.query)
            return self.upload(safe_name(query.get("name", [""])[0]))
        size = self.body(FORM_LIMIT)
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            raise Problem(400, "Send JSON")
        try:
            form = json.loads(self.rfile.read(size))
        except ValueError as exc:
            raise Problem(400, "Send valid JSON") from exc
        if not isinstance(form, dict):
            raise Problem(400, "Send a JSON object")
        server, path = self.server, address.path
        if path == "/api/settings":
            server.settings.update(**commands.check_settings(form))
            self.reply(server.shown_settings())
        elif path == "/api/interview":
            engines = {name: e["ready"] for name, e in server.state()["engines"].items()}
            try:
                found = plan(form, engines)
            except ValueError as exc:
                raise Problem(400, str(exc)) from exc
            chosen = commands.score_options(form | found["score"])
            self.reply(found | {"score": {k: v for k, v in chosen.items() if v}})
        elif path == "/api/convert":
            self.reply(server.convert(form))
        elif match := re.fullmatch(r"/api/jobs/(\w+)/cancel", path):
            job = server.job(match[1])
            if not server.jobs.cancel(job):
                raise Problem(409, "This job has already ended")
            self.reply(server.job_view(job))
        elif match := re.fullmatch(r"/api/runs/([^/]+)/([^/]+)/edit", path):
            self.reply(server.edit_pass(unquote(match[1]), match[2], form))
        elif path.removeprefix("/api/") in commands.BUILD and path.startswith("/api/"):
            self.reply(server.start(path.removeprefix("/api/"), form))
        else:
            raise Problem(404, "No such action")

    def upload(self, name):
        left = self.body(UPLOAD_LIMIT)
        folder = self.server.root / "work" / "uploads" / uuid.uuid4().hex
        folder.mkdir(parents=True)
        part = folder / (name + ".part")
        try:
            with part.open("xb") as stream:
                while left:
                    block = self.rfile.read(min(left, 1 << 20))
                    if not block:
                        raise ConnectionError("The upload stopped early")
                    stream.write(block)
                    left -= len(block)
            path = part.rename(folder / name)
        except BaseException:
            part.unlink(missing_ok=True)
            folder.rmdir()
            raise
        self.reply(dict(name=name, path=self.server.relative(path), audio=describe(path)))

    def answer(self):
        if self.headers.get("Host", "").lower() not in self.server.hosts:
            raise Problem(403, "Unexpected host name")
        address = urlsplit(self.path)
        query = {name: values[0] for name, values in parse_qs(address.query).items()}
        if address.path == "/" and "token" in query:
            if not secrets.compare_digest(query["token"].encode(), self.server.token.encode()):
                return self.reply(LOCKED.encode(), TEXT, 403)
            cookie = f"{self.server.cookie}={self.server.token}; Path=/; HttpOnly; SameSite=Strict"
            return self.reply(b"", TEXT, HTTPStatus.SEE_OTHER, Location="/", Set_Cookie=cookie)
        if not self.allowed():
            if address.path == "/":
                return self.reply(LOCKED.encode(), TEXT, 403)
            raise Problem(403, LOCKED)
        if address.path == "/":
            # Only this page can read the token, because other sites cannot read our replies.
            page = (STATIC / "index.html").read_text(encoding="utf-8")
            return self.reply(page.replace("{{token}}", self.server.token).encode(),
                              "text/html; charset=utf-8", Content_Security_Policy=PAGE_POLICY)
        if address.path in PAGES:
            path, kind = PAGES[address.path]
            return self.reply(path.read_bytes(), kind)
        if address.path == "/api/state":
            return self.reply(self.server.state())
        if address.path == "/api/runs":
            return self.reply({"runs": self.server.list_runs()})
        if match := re.fullmatch(r"/api/runs/([^/]+)/([^/]+)", address.path):
            return self.reply(self.server.run_detail(unquote(match[1]), match[2]))
        if address.path == "/api/outputs":
            return self.reply({"outputs": self.server.runs.outputs()})
        if address.path == "/api/uploads":
            return self.reply({"files": self.server.runs.uploads()})
        if address.path == "/api/audio":
            path = self.server.artifact(query.get("path"))
            info = describe(path)
            return self.reply(dict(info, peaks=peaks(path)) if info else {"duration_s": None})
        if address.path == "/api/settings":
            return self.reply(self.server.shown_settings())
        if address.path == "/api/studio":
            return self.reply(self.server.studio())
        if address.path == "/api/interview":
            return self.reply(catalogue())
        if address.path == "/api/jobs":
            return self.reply({"jobs": self.server.jobs.list()})
        if match := re.fullmatch(r"/api/jobs/(\w+)", address.path):
            return self.reply(self.server.job_view(self.server.job(match[1])))
        if address.path == "/api/doctor":
            return self.reply(self.server.doctor(query.get("device", "auto"),
                                                 query.get("models_dir")
                                                 or self.server.settings.data.get("models_dir"),
                                                 query.get("probe_pdf") == "1"))
        if address.path == "/api/file":
            return self.send_file(self.server.artifact(query.get("path")),
                                  query.get("download") == "1")
        raise Problem(404, "No such page")

    def send_file(self, path, download):
        kind = INLINE.get(path.suffix.lower())
        how = "inline" if kind and not download else "attachment"
        with path.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            part = byte_range(self.headers.get("Range"), size)
            first, last = part or (0, size - 1)
            headers = {"Content-Range": f"bytes {first}-{last}/{size}"} if part else {}
            self.begin(206 if part else 200, kind or "application/octet-stream", last - first + 1,
                       Accept_Ranges="bytes", **headers,
                       Content_Disposition=f"{how}; filename*=UTF-8''{quote(path.name)}")
            stream.seek(first)
            left = last - first + 1
            while left and (block := stream.read(min(left, 1 << 16))):
                self.wfile.write(block)
                left -= len(block)
            if left:
                self.close_connection = True  # the file shrank while it was sent


def create_server(root, host="127.0.0.1", port=8765, allow_dirs=(), allow_remote=False,
                  program=None):
    if host not in LOOPBACK:
        if not allow_remote:
            raise ValueError(f"{host} is reachable from other machines. "
                             "Add --allow-remote if you want that")
        if host in ("", "0.0.0.0", "::"):
            raise ValueError("Pass this machine's own address with --host")
    for folder in allow_dirs:
        if not Path(folder).is_dir():
            raise ValueError(f"--allow-dir {folder} is not a folder")
    last = min(port + PORTS_TO_TRY, 65535) if port else 0
    for candidate in range(port, last + 1):
        try:
            server = Server((host, candidate), Handler)
            break
        except OSError:
            if candidate == last:
                raise
    server.prepare(Path(root), allow_dirs, program or cli_program())
    return server


def stop_on_signals():
    """Closing the terminal also stops running jobs."""
    def stop(*_):
        raise KeyboardInterrupt
    if threading.current_thread() is not threading.main_thread():
        return {}
    numbers = [getattr(signal, n) for n in ("SIGTERM", "SIGHUP", "SIGBREAK") if hasattr(signal, n)]
    return {number: signal.signal(number, stop) for number in numbers}


def serve(host, port, browser, allow_dirs, allow_remote):
    with create_server(Path.cwd(), host, port, allow_dirs, allow_remote) as server:
        if host not in LOOPBACK:
            print("Warning: other machines can reach this server, and traffic is not encrypted.",
                  file=sys.stderr)
        if port and server.server_port != port:
            print(f"Port {port} is busy. Using {server.server_port}.")
        print(f"Scoreflow is running. Press Ctrl+C to stop.\n{server.url}", flush=True)
        if browser:
            webbrowser.open(server.url)
        before = stop_on_signals()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("Stopping. Unfinished jobs are cancelled.")
        finally:
            for number, handler in before.items():
                signal.signal(number, handler)
    return 0
