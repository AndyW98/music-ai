"""Run Rubato from its own Python environment. No Rubato code is imported or bundled."""

import json
import os
from pathlib import Path
import subprocess
import tempfile

import pretty_midi
import soundfile as sf

# Release v1 of github.com/nctamer/rubato-transcription, under AGPL-3.0.
CHECKPOINT_SHA256 = "131649ff95b80713bd327b63d37b2771e1175b3c1c9aa4242a783c67bf27b1fc"
PROBE = """import json, torch, rubato
from importlib.metadata import version
print(json.dumps({"version": version("rubato-transcription"), "torch": torch.__version__,
                  "cuda": torch.cuda.is_available()}))"""


def call(command):
    try:
        return subprocess.run([str(c) for c in command], check=True, capture_output=True,
                              text=True, encoding="utf-8", errors="replace").stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = (getattr(exc, "stderr", None) or str(exc)).strip()[-500:]
        raise ValueError(f"Rubato worker failed: {detail}") from exc


def inspect(worker, models_dir, digest):
    """Versions in the worker's environment, and whether the checkpoint is release v1."""
    worker = Path(worker).absolute()
    if not worker.is_file():
        raise ValueError(f"No worker at {worker}")
    info = json.loads(call([worker, "-c", PROBE]).strip().splitlines()[-1])
    weights = Path(models_dir or ".") / "rubato.ckpt"
    found = models_dir is not None and weights.is_file()
    return dict(info, checkpoint=digest(weights) == CHECKPOINT_SHA256 if found else None)


def load(worker, models_dir, device, digest):
    if worker is None:
        raise ValueError("rubato requires --worker with the Python of its own environment")
    # Keep a virtual environment's own path. Following its link would leave the environment.
    worker = Path(worker).absolute()
    if not worker.is_file():
        raise ValueError(f"No worker at {worker}")
    weights = Path(models_dir or ".").resolve() / "rubato.ckpt"
    if models_dir is None or not weights.is_file():
        raise ValueError("rubato requires --models-dir with rubato.ckpt")
    fingerprint = digest(weights)
    if fingerprint != CHECKPOINT_SHA256:
        raise ValueError("rubato.ckpt does not match the v1 release checksum")
    info = json.loads(call([worker, "-c", PROBE]).strip().splitlines()[-1])
    if device == "cuda" and not info["cuda"]:
        raise ValueError("CUDA unavailable in the Rubato environment")
    chosen = "cuda" if info["cuda"] and device != "cpu" else "cpu"

    def infer(audio):
        files = {}
        with tempfile.TemporaryDirectory(prefix="scoreflow-") as name:
            folder = Path(name)
            samples, rate = sf.read(audio, dtype="float32")
            sf.write(folder / "take.wav", samples, rate, subtype="PCM_16")
            for mode, suffix in (("midi", "mid"), ("score", "musicxml")):
                call([worker, "-m", "rubato.cli", weights, folder / "take.wav", "--mode", mode,
                      "--device", chosen, "--threads", min(8, os.cpu_count() or 1),
                      "--out-dir", folder])
                call([worker, "-m", "rubato.convert", mode, folder / f"take.{mode}.txt",
                      folder / f"take.{suffix}"])
                files[f"rubato.{mode}.txt"] = (folder / f"take.{mode}.txt").read_bytes()
            files["rubato.musicxml"] = (folder / "take.musicxml").read_bytes()
            midi = pretty_midi.PrettyMIDI(str(folder / "take.mid"))
        notes = [(n.start, n.end, n.pitch, max(1, n.velocity))
                 for part in midi.instruments for n in part.notes if n.end > n.start]
        return [("Piano", 0, False, sorted(notes))], {"files": files}

    return infer, {"device": chosen, "version": info["version"], "torch": info.get("torch"),
                   "weights": {"rubato.ckpt": fingerprint}, "peak_process_bytes": None}
