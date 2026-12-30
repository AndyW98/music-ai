"""Ask a running Unsloth Studio to separate a recording. Only its local HTTP API is used."""

from contextlib import closing
from http.client import HTTPConnection, HTTPException, HTTPSConnection
import json
import os
import re
import shutil
import sys
from urllib.parse import quote, urlsplit

URL = "http://127.0.0.1:8888"
KEY = "UNSLOTH_API_KEY"
CHECK_S = 20
WORK_S = 3600  # a load or a separation on a slow computer
SAY = "Studio: "
READY = SAY + "the stems are ready"


def say(message):
    print(SAY + message, file=sys.stderr, flush=True)


def check_url(url):
    try:
        parts = urlsplit(url)
        good = (parts.scheme in ("http", "https") and parts.hostname and parts.port != 0
                and parts.username is None and not parts.query and not parts.fragment)
    except ValueError:
        good = False
    if not good:
        raise ValueError(f"Use a Studio address such as {URL}")
    return url.rstrip("/")


class Studio:
    def __init__(self, url=None, key=None):
        self.url, self.key = check_url(url or URL), key
        self.parts = urlsplit(self.url)

    def call(self, method, path, body=None, target=None, timeout=CHECK_S):
        """One request. http.client neither uses proxies nor follows redirects with the key."""
        kind = HTTPSConnection if self.parts.scheme == "https" else HTTPConnection
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        if isinstance(body, dict):
            body, headers["Content-Type"] = json.dumps(body), "application/json"
        elif body is not None:
            headers |= {"Content-Type": "application/octet-stream",
                        "Content-Length": str(os.fstat(body.fileno()).st_size)}
        with closing(kind(self.parts.hostname, self.parts.port, timeout=timeout)) as connection:
            try:
                connection.request(method, self.parts.path + path, body, headers)
                response = connection.getresponse()
                if target and response.status == 200:
                    with target.open("xb") as stream:
                        shutil.copyfileobj(response, stream)
                    return None
                data = response.read()
            except TimeoutError as exc:
                raise ValueError(f"Unsloth Studio took too long to answer at {self.url}") from exc
            except (OSError, HTTPException) as exc:
                raise ValueError(f"Unsloth Studio is not answering at {self.url}. Start it, or "
                                 "correct its address") from exc
        try:
            data = json.loads(data)
        except ValueError:
            data = None
        status, detail = response.status, data.get("detail") if isinstance(data, dict) else None
        # Slow calls answer 200 first and put a later failure in the body.
        if isinstance(data, dict) and isinstance(late := data.get("_deferred_error"), dict):
            status, detail = late.get("status_code"), late.get("detail")
        if status == 401:
            raise ValueError("Unsloth Studio needs a valid API key. Make one with full access in "
                             f"Studio under Settings > API, then save it in Setup or set {KEY}")
        if status not in (200, 201):
            detail = detail if isinstance(detail, str) else json.dumps(detail)
            raise ValueError(f"Unsloth Studio refused ({status}): {detail[:500]}")
        if not isinstance(data, dict):
            raise ValueError(f"{self.url} does not answer like Unsloth Studio")
        return data

    def status(self):
        return self.call("GET", "/api/inference/status")

    def models(self):
        """Models that split music into instruments. Others split speakers or repair sound."""
        rows = self.call("GET", "/api/inference/audio/catalog").get("models")
        return [dict(id=r["id"], name=r.get("display_name") or r["id"],
                     downloaded=bool(r.get("downloaded")), size_bytes=r.get("size_bytes"))
                for r in rows or [] if isinstance(r, dict) and r.get("id")
                and "separate" in (r.get("workflows") or []) and not r.get("unsupported_reason")
                and r.get("separation_goal") in (None, "stems")]

    def use(self, model):
        """Make sure that Studio has this model loaded."""
        rows = {row["id"]: row for row in self.models()}
        if model not in rows:
            raise ValueError(f"Studio has no separation model {model}. "
                             f"It offers: {', '.join(rows) or 'none'}")
        if not rows[model]["downloaded"]:
            raise ValueError(f"Download {rows[model]['name']} in Unsloth Studio first")
        status = self.status()
        names = {str(status.get(k) or "").lower() for k in ("model_identifier", "active_model")}
        if model.lower() in names and "separate" in (status.get("audio_workflows") or []):
            return
        say(f"loading {rows[model]['name']}")
        self.call("POST", "/api/inference/load",
                  {"model_path": model, "use_saved_settings": True}, timeout=WORK_S)

    def separate(self, audio, model, folder):
        """Save one WAV per stem in folder. Returns the stems and Studio's id for them."""
        self.use(model)
        say("sending the recording")
        with audio.open("rb") as stream:
            sent = self.call("POST", f"/api/inference/audio/inputs?name={quote(audio.name[:200])}",
                             stream, timeout=WORK_S)
        say("separating")
        done = self.call("POST", "/api/inference/audio/run", {
            "workflow": "separate", "model": model,
            "inputs": {"source": {"input_id": sent.get("id")}}}, timeout=WORK_S)
        stems, clips = {}, done.get("clips")
        for clip in clips if isinstance(clips, list) else []:
            role, name = str(clip.get("role")).lower(), str(clip.get("id"))
            # Both become part of a path.
            if not re.fullmatch(r"[a-z0-9][a-z0-9 _-]{0,40}", role) or role in stems \
                    or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
                raise ValueError(f"Studio returned an unexpected stem {role!r}")
            stems[role] = folder / f"{role}.wav"
            self.call("GET", f"/api/inference/audio/gallery/{name}/file", target=stems[role],
                      timeout=WORK_S)
        if not stems:
            raise ValueError("Studio returned no stems")
        print(READY, file=sys.stderr, flush=True)
        return dict(sorted(stems.items())), done.get("group_id")


def describe(url=None, key=None):
    """What Studio offers, or why it cannot be used."""
    found = dict(url=url or URL, ready=False, reason=None, loaded=None, models=[])
    try:
        studio = Studio(url, key)
        found["models"] = studio.models()
        found["loaded"] = studio.status().get("active_model")
        found["ready"] = any(m["downloaded"] for m in found["models"])
        if not found["ready"]:
            found["reason"] = ("Download a separation model such as HTDemucs on Studio's "
                               "Audio page first")
    except ValueError as exc:
        found["reason"] = str(exc)
    return found
