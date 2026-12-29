"""Provision the Scoreflow web interface: packages, model weights and settings.

The one-click launchers run this with the interpreter that will serve the page:

    python -m scoreflow.setup

It installs what is missing and skips what is already there, so it is safe to
run on every start. It needs an internet connection for the first run only.
"""

import argparse
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "models"
RUBATO_VENV = ROOT / ".rubato-venv"
SETTINGS = ROOT / "work" / "web" / "settings.json"

CORE = ("numpy", "scipy", "soundfile", "pyloudnorm", "mir_eval", "pretty_midi")
DETTATO_REPOS = ("dettato", "dettato-evidence", "dettato-grouper", "dettato-drums")
DETTATO_FILES = ("config.json", "model.safetensors")
HF_URL = "https://huggingface.co/kobimusic/{repo}/resolve/main/{file}"
RUBATO_CKPT = ("https://github.com/nctamer/rubato-transcription/releases/download/"
               "v1/rubato.ckpt")
RUBATO_PACKAGE = "git+https://github.com/nctamer/rubato-transcription.git@v1.0.1"
BASIC_PITCH_DEPS = ("onnxruntime", "librosa", "resampy<0.4.3", "scikit-learn",
                    "typing-extensions", "setuptools<81")


def say(message):
    print(message, flush=True)


def have(module):
    return importlib.util.find_spec(module) is not None


def installer(python=sys.executable):
    """The pip command for an interpreter, using uv when it is installed."""
    uv = shutil.which("uv")
    if uv:
        return [uv, "pip", "install", "--python", str(python)]
    return [str(python), "-m", "pip", "install"]


def install(packages, python=sys.executable, index=None, extra=()):
    command = installer(python) + list(packages) + list(extra)
    if index:
        command += ["--index-url", index]
    say("Installing " + " ".join(packages) + " ...")
    done = subprocess.run(command)
    if done.returncode:
        raise SystemExit(f"Could not install {' '.join(packages)}")


def ensure_pip(python=sys.executable):
    if shutil.which("uv") is None and not have("pip"):
        subprocess.run([str(python), "-m", "ensurepip", "--upgrade"], check=True)


def install_core():
    missing = [name for name in CORE if not have(name)]
    if missing:
        ensure_pip()
        install(["-r", str(ROOT / "requirements.txt")])


def torch_index():
    return ("https://download.pytorch.org/whl/cu128" if shutil.which("nvidia-smi")
            else "https://download.pytorch.org/whl/cpu")


def install_engines():
    if not have("torch"):
        ensure_pip()
        install(["torch"], index=torch_index())
    if not have("dettato"):
        ensure_pip()
        install(["dettato==2.0.1"])
    if not have("basic_pitch"):
        ensure_pip()
        install(["basic-pitch==0.4.0"], extra=["--no-deps"])
        install(list(BASIC_PITCH_DEPS))


def download(url, target):
    if target.is_file() and target.stat().st_size > 0:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    try:
        shown = target.relative_to(ROOT).as_posix()
    except ValueError:
        shown = str(target)
    say(f"Downloading {shown} ...")
    with urllib.request.urlopen(url) as source, part.open("wb") as sink:
        shutil.copyfileobj(source, sink, 1 << 20)
    part.replace(target)


def dettato_weights():
    for repo in DETTATO_REPOS:
        for name in DETTATO_FILES:
            download(HF_URL.format(repo=repo, file=name), MODELS / repo / name)


def rubato():
    """Rubato lives in its own environment. Return the path of its Python."""
    worker = RUBATO_VENV / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not worker.is_file():
        say("Creating Rubato's environment ...")
        subprocess.run([sys.executable, "-m", "venv", str(RUBATO_VENV)], check=True)
    if not worker.is_file():
        raise SystemExit("Could not create Rubato's environment.")
    ready = subprocess.run([str(worker), "-c", "import rubato, soundfile"],
                           capture_output=True).returncode == 0
    if not ready:
        say("Installing Rubato ...")
        done = subprocess.run(installer(worker) + ["soundfile", RUBATO_PACKAGE])
        if done.returncode:
            raise SystemExit("Could not install Rubato.")
    download(RUBATO_CKPT, MODELS / "rubato.ckpt")
    return worker


def remember(worker=None):
    data = {}
    try:
        data = json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    data["models_dir"] = str(MODELS)
    if worker:
        data["worker"] = str(worker)
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(data, indent=2), encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m scoreflow.setup")
    parser.add_argument("--without-rubato", action="store_true",
                        help="Skip Rubato's separate environment and its checkpoint")
    args = parser.parse_args(argv)
    install_core()
    install_engines()
    dettato_weights()
    worker = None if args.without_rubato else rubato()
    remember(worker)
    say("Setup finished.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
