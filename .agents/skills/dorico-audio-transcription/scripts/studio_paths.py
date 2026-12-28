#!/usr/bin/env python3
"""Locate Unsloth Studio's local data folder from inside an agent sandbox.

The agent sandbox redirects HOME/USERPROFILE to the project directory, so
``os.path.expanduser("~")`` does NOT point at the real user profile and
``~/.unsloth`` is not found.  The real profile is recovered from the working
directory (``C:\\Users\\<name>\\...``) or by scanning ``<drive>:\\Users\\*``.

Resolution order:
  1. explicit environment override (``UNSLOTH_STUDIO_DIR`` / ``UNSLOTH_AUDIO_GALLERY`` /
     ``UNSLOTH_AUDIO_INPUTS``),
  2. ``~/.unsloth/studio`` (when HOME is not redirected),
  3. ``<profile>/.unsloth/studio`` for the profile the working directory sits in,
  4. any ``<drive>:\\Users\\*/.unsloth/studio`` that exists.
"""
from __future__ import annotations

import glob
import os


def _candidates() -> list[str]:
    out: list[str] = []
    home = os.path.expanduser("~")
    out.append(os.path.join(home, ".unsloth", "studio"))

    # Recover the real profile from the cwd: C:\Users\<name>\Documents\...
    cwd = os.path.abspath(os.getcwd())
    parts = cwd.split(os.sep)
    lowered = [p.lower() for p in parts]
    if "users" in lowered:
        i = lowered.index("users")
        if i + 1 < len(parts):
            out.append(os.path.join(*parts[: i + 2], ".unsloth", "studio"))

    drive = os.path.splitdrive(cwd)[0] or "C:"
    for hit in glob.glob(os.path.join(drive + os.sep, "Users", "*", ".unsloth", "studio")):
        out.append(hit)

    seen: set[str] = set()
    unique: list[str] = []
    for path in out:
        key = os.path.normcase(os.path.abspath(path))
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def studio_dir() -> str:
    """Unsloth Studio's data folder (``.../.unsloth/studio``), or a clear error."""
    override = os.environ.get("UNSLOTH_STUDIO_DIR")
    if override:
        return override
    for path in _candidates():
        if os.path.isdir(path):
            return path
    raise SystemExit(
        "Unsloth Studio folder not found. Tried:\n  "
        + "\n  ".join(_candidates())
        + "\nSet UNSLOTH_STUDIO_DIR to point at it. The sandbox may not be able to "
        "reach it (needs sandbox level low or full access)."
    )


def audio_gallery() -> str:
    override = os.environ.get("UNSLOTH_AUDIO_GALLERY")
    return override or os.path.join(studio_dir(), "audio")


def audio_inputs() -> str:
    override = os.environ.get("UNSLOTH_AUDIO_INPUTS")
    return override or os.path.join(audio_gallery(), "inputs")
