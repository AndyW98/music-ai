#!/usr/bin/env python3
"""Copy the stems of an Unsloth Studio HTDemucs separation into a run folder.

Studio stores every Audio-page clip in its gallery as

    <clip_id>.wav
    <clip_id>.json   (role, workflow, group_id, prompt, duration_s, sample_rate)

so the agent can list a separation by reading the sidecars and copy the stems
without the HTTP API (whose audio routes need authentication the sandbox does
not have).  Picks the newest group whose prompt matches, copies each role to

    <run_folder>/stems/<role>.wav

Prints the group and the files written.  Needs read access to Studio's audio
folder (sandbox level low, or full access on Windows).

Usage:
    python fetch_stems.py <run_folder> [prompt-substring]
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from studio_paths import audio_gallery  # noqa: E402


def groups(gallery: str) -> dict:
    out: dict = {}
    for sidecar in glob.glob(os.path.join(gallery, "*.json")):
        try:
            meta = json.load(open(sidecar, encoding="utf-8"))
        except Exception:
            continue
        if meta.get("workflow") != "separate":
            continue
        gid = meta.get("group_id") or ("solo-" + os.path.basename(sidecar)[:-5])
        entry = out.setdefault(gid, {
            "prompt": meta.get("prompt"),
            "duration_s": meta.get("duration_s"),
            "created_at": meta.get("created_at") or "",
            "stems": {},
        })
        entry["stems"][meta.get("role") or "stem"] = os.path.basename(sidecar)[:-5]
    return out


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("usage: fetch_stems.py <run_folder> [prompt-substring]")
    run_folder = sys.argv[1]
    want = sys.argv[2] if len(sys.argv) > 2 else None
    gallery = audio_gallery()
    if not os.path.isdir(gallery):
        raise SystemExit(
            "Studio audio gallery not found: %s\n"
            "The sandbox cannot reach it (needs sandbox level low or full access). "
            "Set UNSLOTH_AUDIO_GALLERY to point elsewhere." % gallery
        )
    found = groups(gallery)
    candidates = [(gid, info) for gid, info in found.items()
                  if not want or want.lower() in (info["prompt"] or "").lower()]
    if not candidates:
        raise SystemExit("no separation group matched %r; groups: %s"
                         % (want, [i["prompt"] for i in found.values()]))
    gid, info = max(candidates, key=lambda kv: kv[1]["created_at"])
    print("group", gid, "prompt", info["prompt"], "dur", info["duration_s"],
          "created", info["created_at"])
    out = os.path.join(run_folder, "stems")
    os.makedirs(out, exist_ok=True)
    for role, clip_id in sorted(info["stems"].items()):
        src = os.path.join(gallery, clip_id + ".wav")
        if not os.path.exists(src):
            print("  missing", role, src)
            continue
        dst = os.path.join(out, role + ".wav")
        shutil.copyfile(src, dst)
        print("  ", role, os.path.getsize(dst), "bytes <-", clip_id)
    print("wrote", out)


if __name__ == "__main__":
    main()
