"""A stand-in for Unsloth Studio's local server. It answers only the calls Scoreflow makes."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import threading
from urllib.parse import parse_qs, urlsplit

import soundfile as sf

KEY = "sk-unsloth-test"
DEMUCS = "audio-cpp/audio.cpp-gguf/HTDemucs-GGUF"
ROFORMER = "audio-cpp/audio.cpp-gguf/BS-RoFormer-GGUF"


def row(name, **changes):
    return dict(id=f"audio-cpp/audio.cpp-gguf/{name}", display_name=name.removesuffix("-GGUF"),
                task="sep", workflows=["separate"], separation_goal="stems", size_bytes=400,
                downloaded=True, unsupported_reason=None) | changes


class FakeStudio(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.loaded = "unsloth/some-chat-model"
        self.models = [row("HTDemucs-GGUF"), row("BS-RoFormer-GGUF", downloaded=False),
                       row("Speakers-GGUF", separation_goal="speakers"),
                       row("Speech-GGUF", task="tts", workflows=["speak"], separation_goal=None),
                       row("Broken-GGUF", unsupported_reason="Not yet")]
        # Shares of the recording, so that the stems add up to whatever was sent.
        self.shares = {"vocals": .5, "drums": .2, "bass": .3}
        self.calls, self.files, self.load_error, self.hold = [], {}, None, None

    def called(self, path):
        return [body for name, body in self.calls if name == path]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, status=200):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_call(self):
        studio, address = self.server, urlsplit(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path = address.path.removeprefix("/api/inference")
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self.reply({"detail": "Invalid or expired token"}, 401)
        if path == "/audio/catalog":
            return self.reply({"source": "hub", "fetched_at": 0, "models": studio.models})
        if path == "/status":
            separates = studio.loaded in [m["id"] for m in studio.models if m["task"] == "sep"]
            return self.reply({"active_model": studio.loaded, "model_identifier": studio.loaded,
                               "audio_workflows": ["separate"] if separates else []})
        if path == "/audio/inputs":
            studio.calls.append((path, parse_qs(address.query)["name"][0]))
            studio.sent = body
            return self.reply({"id": "a" * 32}, 201)
        if path.startswith("/audio/gallery/"):
            return self.reply(studio.files[path.split("/")[3]])
        studio.calls.append((path, json.loads(body)))
        if path == "/load":
            if studio.load_error:
                # Studio answers slow loads with 200 and spaces before the real result.
                return self.reply(b"   " + json.dumps({"_deferred_error": {
                    "status_code": 500, "detail": studio.load_error}}).encode())
            studio.loaded = json.loads(body)["model_path"]
            return self.reply({"model": studio.loaded})
        if path == "/audio/run":
            if studio.hold:
                studio.hold.wait(30)
            samples, rate = sf.read(io.BytesIO(studio.sent))
            clips = []
            for number, (role, share) in enumerate(studio.shares.items()):
                stream = io.BytesIO()
                sf.write(stream, samples * share, rate, format="WAV", subtype="FLOAT")
                studio.files[f"clip{number}"] = stream.getvalue()
                clips.append({"id": f"clip{number}", "role": role})
            return self.reply({"clips": clips, "group_id": "b" * 32, "model": studio.loaded})
        self.reply({"detail": "Not found"}, 404)

    do_GET = do_POST = handle_call


@contextmanager
def running():
    studio = FakeStudio()
    thread = threading.Thread(target=studio.serve_forever, kwargs={"poll_interval": .01})
    thread.start()
    try:
        yield studio
    finally:
        studio.shutdown()
        studio.server_close()
        thread.join()
