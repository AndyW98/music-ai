"""Check that supplied stems belong to a recording before transcribing them."""

import json
import math
from pathlib import Path

import numpy as np
from scipy.signal import correlate, resample_poly
import soundfile as sf

MIN_CORRELATION = .99
MAX_LAG_S = .001
LENGTH_TOLERANCE_S = .02


def read_mono(path, start_s, end_s):
    rate = sf.info(path).samplerate
    samples, _ = sf.read(path, start=round(start_s * rate), stop=round(end_s * rate),
                         dtype="float32", always_2d=True)
    return samples.mean(axis=1), rate


def find_stems(folder):
    paths = sorted(p for p in folder.iterdir() if p.suffix.lower() in (".wav", ".flac", ".ogg"))
    if not paths:
        raise ValueError(f"No stems in {folder}")
    if len({p.stem for p in paths}) != len(paths):
        raise ValueError("Stem names must be unique")
    return {p.stem: p for p in paths}


def find_studio_group(folder, group):
    """Stems of one named separation in Unsloth Studio's gallery. Never picks by recency."""
    root = folder or Path.home() / ".unsloth" / "studio"
    gallery = root / "audio" if (root / "audio").is_dir() else root
    if not gallery.is_dir():
        raise ValueError(f"No Studio folder at {root}. Pass it with --studio-dir")
    groups = {}
    for sidecar in sorted(gallery.glob("*.json")):
        try:
            clip = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(clip, dict) and clip.get("workflow") == "separate" and clip.get("group_id"):
            groups.setdefault(clip["group_id"], []).append((clip, sidecar.with_suffix(".wav")))
    if group not in groups:
        newest = sorted(groups.items(), key=lambda g: str(g[1][0][0].get("created_at")))[-5:]
        listing = "; ".join(f"{name} ({clips[0][0].get('prompt')})" for name, clips in newest)
        raise ValueError("Name one separation with --studio-group. "
                         f"Newest last: {listing or 'none found'}")
    roles = [clip.get("role") for clip, _ in groups[group]]
    for role in roles:
        if roles.count(role) > 1:
            raise ValueError(f"Studio group {group} has two clips for {role}")
    stems = {}
    for role, (_, path) in zip(roles, groups[group]):
        if role not in ("vocals", "drums", "bass", "other"):
            raise ValueError(f"Unexpected Studio stem {role!r}")
        if not path.is_file():
            raise ValueError(f"Studio audio missing for {role} ({path})")
        stems[role] = path
    return dict(sorted(stems.items()))


def check_stems(audio, stems, start_s, end_s):
    """Return lag, correlation and gain of the summed stems against the recording."""
    duration = sf.info(audio).duration
    for name, path in stems.items():
        if abs(sf.info(path).duration - duration) > LENGTH_TOLERANCE_S:
            raise ValueError(f"Stem {name} has a different length from the recording")
    mix, rate = read_mono(audio, start_s, end_s)
    total = np.zeros_like(mix)
    for path in stems.values():
        samples, own = read_mono(path, start_s, end_s)
        if own != rate:
            common = math.gcd(own, rate)
            samples = resample_poly(samples, rate // common, own // common)
        size = min(len(samples), len(total))
        total[:size] += samples[:size]
    power = float(np.linalg.norm(mix) * np.linalg.norm(total))
    if not power:
        raise ValueError("The recording or its stems are silent")
    # Search one second either way for a constant delay.
    span = min(rate, len(mix) - 1)
    matches = correlate(total, mix, method="fft")[len(mix)-1-span:len(mix)+span]
    lag = (int(np.argmax(matches)) - span) / rate
    if abs(lag) > MAX_LAG_S and matches.max() / power >= .95:
        raise ValueError(f"Stems are {abs(lag):.3f} s {'late' if lag > 0 else 'early'}")
    correlation = float(mix @ total) / power
    if correlation < MIN_CORRELATION:
        raise ValueError(f"Stems do not add up to the recording (correlation {correlation:.3f}, "
                         f"needs {MIN_CORRELATION})")
    return {"correlation": correlation, "lag_s": lag,
            "gain": float(np.linalg.norm(total) / np.linalg.norm(mix))}
