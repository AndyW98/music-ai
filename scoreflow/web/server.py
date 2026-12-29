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
import socketserver
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, quote, urlsplit
import webbrowser

from .runs import Runs

STATIC = Path(__file__).parent / "static"
PAGES = {"/": ("index.html", "text/html; charset=utf-8"),
         "/app.css": ("app.css", "text/css; charset=utf-8"),
         "/app.js": ("app.js", "text/javascript; charset=utf-8")}
PAGE_POLICY = "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
TEXT = "text/plain; charset=utf-8"
# Everything else is a download, so a file can never run script as this site.
INLINE = {".json": "application/json", ".pdf": "application/pdf", ".wav": "audio/wav",
          ".flac": "audio/flac", ".ogg": "audio/ogg", ".mp3": "audio/mpeg", ".md": TEXT,
          ".txt": TEXT, ".csv": TEXT, ".musicxml": TEXT}
LOOPBACK = ("127.0.0.1", "localhost")
PORTS_TO_TRY = 20
DOCTOR_CACHE_S = 30
DOCTOR_TIMEOUT_S = 180
LOCKED = ("This page needs the link printed by the Scoreflow server. Open that link again. "
          "If you no longer have it, stop the server and start it again.")


class Problem(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows this option would let two servers share one port.
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        # Skip HTTPServer's reverse name lookup, which can take seconds.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def prepare(self, root, allow_dirs):
        self.root = root.resolve()
        self.token = secrets.token_urlsafe(24)
        # Browsers share cookies between ports, so name the port.
        self.cookie = f"scoreflow_{self.server_port}"
        self.hosts = {f"{name}:{self.server_port}" for name in (*LOOPBACK, self.server_name)}
        self.folders = [self.root / "runs", self.root / "outputs", self.root / "work" / "uploads",
                        *(Path(os.path.abspath(d)) for d in allow_dirs)]
        self.runs = Runs(self.root)
        self.doctor_lock, self.doctor_results = threading.Lock(), {}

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
        if probe_pdf:
            command += ["--probe-pdf"]
        with self.doctor_lock:
            known = self.doctor_results.get(tuple(command))
            if known and time.monotonic() - known[0] < DOCTOR_CACHE_S:
                return known[1]
            package = str(Path(__file__).resolve().parents[2])
            paths = [package, *filter(None, [os.environ.get("PYTHONPATH")])]
            env = dict(os.environ, PYTHONUTF8="1", PYTHONUNBUFFERED="1",
                       PYTHONPATH=os.pathsep.join(paths))
            try:
                done = subprocess.run(command, cwd=self.root, env=env, capture_output=True,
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
        # Rubato lives in its own environment, which this server cannot see.
        return dict(root=str(self.root), python=platform.python_version(),
                    interpreter=sys.executable, folders=[str(f) for f in self.folders],
                    engines={"basic-pitch": installed("basic-pitch"),
                             "dettato": installed("dettato"), "rubato": None})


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
        self.started = False
        try:
            self.answer()
        except Problem as exc:
            self.reply({"error": str(exc)}, status=exc.status)
        except (ConnectionError, TimeoutError):
            self.close_connection = True  # the browser went away
        except Exception as exc:  # keep serving, and tell the page
            self.close_connection = True
            print(f"Scoreflow web error ({type(exc).__name__}: {exc})", file=sys.stderr)
            if not self.started:
                self.reply({"error": f"Server error ({type(exc).__name__}: {exc})"}, status=500)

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
        if address.path in PAGES:
            name, kind = PAGES[address.path]
            return self.reply((STATIC / name).read_bytes(), kind,
                              Content_Security_Policy=PAGE_POLICY)
        if address.path == "/api/state":
            return self.reply(self.server.state())
        if address.path == "/api/runs":
            return self.reply({"runs": self.server.runs.list()})
        if address.path == "/api/doctor":
            return self.reply(self.server.doctor(query.get("device", "auto"),
                                                 query.get("models_dir"),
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


def create_server(root, host="127.0.0.1", port=8765, allow_dirs=(), allow_remote=False):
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
    server.prepare(Path(root), allow_dirs)
    return server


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
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("Stopped.")
    return 0
