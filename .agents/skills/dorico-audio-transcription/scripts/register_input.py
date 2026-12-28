#!/usr/bin/env python3
"""Register a local WAV as an Unsloth Studio audio input.

Studio's audio routes need authentication, so the agent cannot upload through the
HTTP API.  Instead this writes the two files Studio itself keeps for an input into
its inputs folder:

    <id>.wav     the audio (a copy, never a move)
    <id>.json    the sidecar Studio reads (name, duration_s, sample_rate, channels,
                 sha256, bytes, created_at, created_at_epoch, touched_at)

The sidecar is the commit marker: Studio writes it last, and it expires 24 h
later (audio_inputs.TTL_SECONDS).  Re-running is idempotent: an input with the
same sha256 is reused instead of creating a second copy.

Prints the input_id on the first line, then the sidecar JSON.  Pass that id to
the chat MCP tool:

    generate_audio(workflow="separate", source={"input_id": "<id>"})

Needs read/write access to Studio's audio folder, which the agent sandbox has
at sandbox level "low" (or with full access) on Windows:

    C:\\Users\\<user>\\.unsloth\\studio\\audio\\inputs

Usage:
    python register_input.py <wav> [name]
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from studio_paths import audio_inputs  # noqa: E402


def register(path: str, name: str | None = None) -> tuple[str, dict]:
    path = os.path.abspath(path)
    directory = audio_inputs()
    if not os.path.isdir(directory):
        raise SystemExit(
            "Studio audio inputs folder not found: %s\n"
            "The sandbox cannot reach it (needs sandbox level low or full access), "
            "or Unsloth Studio has never stored an audio input. "
            "Set UNSLOTH_AUDIO_INPUTS to point elsewhere." % directory
        )
    data = open(path, "rb").read()
    sha = hashlib.sha256(data).hexdigest()
    # Reuse an input with the same bytes (Studio does the same on a re-upload).
    for entry in os.listdir(directory):
        if not entry.endswith(".json"):
            continue
        try:
            meta = json.load(open(os.path.join(directory, entry), encoding="utf-8"))
        except Exception:
            continue
        if meta.get("sha256") == sha and os.path.exists(os.path.join(directory, entry[:-5] + ".wav")):
            return entry[:-5], meta

    import soundfile as sf  # only needed for the new-input path

    info = sf.info(path)
    input_id = uuid.uuid4().hex
    now = time.time()
    shutil.copyfile(path, os.path.join(directory, input_id + ".wav"))
    meta = {
        "name": name or os.path.basename(path),
        "duration_s": round(float(info.duration), 3),
        "sample_rate": int(info.samplerate),
        "channels": int(info.channels),
        "sha256": sha,
        "bytes": len(data),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "created_at_epoch": now,
        "touched_at": now,
    }
    tmp = os.path.join(directory, "." + input_id + ".json.tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(meta, handle)
    os.replace(tmp, os.path.join(directory, input_id + ".json"))  # commit marker last
    return input_id, meta


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("usage: register_input.py <wav> [name]")
    input_id, meta = register(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
    print(input_id)
    print(json.dumps(meta))
