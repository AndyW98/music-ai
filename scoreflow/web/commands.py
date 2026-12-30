"""Turn page forms into Scoreflow command lines. Every value is checked here first."""

from fractions import Fraction
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess

from ..rhythm import KEYS
from ..studio import check_url
from .interview import METERS

ENGINES = ("basic-pitch", "dettato", "rubato")
RUN_NAME = r"[A-Za-z0-9_-][A-Za-z0-9_.-]*"
SETTINGS = {"models_dir": Path.is_dir, "worker": Path.is_file, "musescore": Path.is_file,
            "studio_dir": Path.is_dir}


class Invalid(ValueError):
    pass


def text(form, name):
    value = form.get(name)
    if value is None:
        return ""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise Invalid(f"{name} must be text")
    value = str(value).strip()
    if "\0" in value or len(value) > 2000:
        raise Invalid(f"{name} is not usable")
    return value


def number(form, name, label):
    value = text(form, name)
    if not value:
        return None
    try:
        if math.isfinite(float(value)):
            return value
    except ValueError:
        pass
    raise Invalid(f"{label} must be a number")


def choice(form, name, allowed, label, default=None):
    value = text(form, name) or default
    if value is not None and value not in allowed:
        raise Invalid(f"Unknown {label} {value!r}")
    return value


def options(**values):
    """--name=value for everything given. The = keeps a leading dash from being an option."""
    return [f"--{name.replace('_', '-')}={value}" for name, value in values.items()
            if value not in (None, "")]


def check_settings(form):
    clean = {}
    for name, value in form.items():
        value = text(form, name)
        if name == "device":
            choice(form, name, ("auto", "cpu", "cuda"), "device")
        elif name == "studio_url":
            try:
                value = check_url(value) if value else ""
            except ValueError as exc:
                raise Invalid(str(exc)) from exc
        elif name == "studio_key":
            if not re.fullmatch(r"[!-~]*", value):
                raise Invalid("The API key must be one word")
        elif name not in SETTINGS:
            raise Invalid(f"Unknown setting {name}")
        elif value:
            value = os.path.abspath(os.path.expanduser(value))
            if not SETTINGS[name](Path(value)):
                kind = "folder" if SETTINGS[name] is Path.is_dir else "file"
                raise Invalid(f"No {kind} at {value}")
        clean[name] = value
    return clean


def rubato_problem(settings):
    if not settings.get("worker"):
        return "Set the Python of Rubato's environment in Setup"
    if not settings.get("models_dir"):
        return "Set the models folder that holds rubato.ckpt in Setup"
    if not (Path(settings["models_dir"]) / "rubato.ckpt").is_file():
        return "Put rubato.ckpt in the models folder named in Setup"
    return None


def transcribe(form, find, settings):
    run = text(form, "run")
    if not re.fullmatch(RUN_NAME, run) or run.endswith("."):
        raise Invalid("Use a run name with only letters, digits, dots, dashes and underscores")
    engine = choice(form, "engine", ENGINES, "engine")
    if not engine:
        raise Invalid("Choose an engine")
    separation = choice(form, "separation", ("none", "stems", "studio"), "separation", "none")
    values = dict(engine=engine, separation=separation,
                  device=choice(form, "device", ("auto", "cpu", "cuda"), "device",
                                settings.get("device") or "auto"),
                  start_s=number(form, "start_s", "Start"), end_s=number(form, "end_s", "End"))
    if engine == "rubato":
        if separation != "none":
            raise Invalid("Rubato reads solo piano, so it cannot use separated stems")
        if problem := rubato_problem(settings):
            raise Invalid(problem)
        values["worker"] = settings["worker"]
    if engine == "dettato" and not settings.get("models_dir"):
        raise Invalid("Set the models folder for dettato in Setup")
    if engine != "basic-pitch":
        values["models_dir"] = settings["models_dir"]
    if separation == "stems":
        folder = text(form, "stems_dir")
        if not folder or not Path(folder).expanduser().is_dir():
            raise Invalid("Give the stems folder")
        values["stems_dir"] = os.path.abspath(os.path.expanduser(folder))
    if separation == "studio":
        if model := text(form, "studio_model"):
            values |= dict(studio_model=model, studio_url=settings.get("studio_url"))
        elif group := text(form, "studio_group"):
            values |= dict(studio_group=group, studio_dir=settings.get("studio_dir"))
        else:
            raise Invalid("Choose a Studio model")
    if separation == "none":
        values["part_name"] = text(form, "part_name")
    else:
        values["keep_stems"] = text(form, "keep_stems")
    return ["transcribe", find(form.get("audio")), *options(run=run, **values)]


def score_options(form):
    """The musical choices that the interview and the score form share."""
    return dict(meter=choice(form, "meter", METERS, "meter"), key=choice(form, "key", KEYS, "key"),
                layout=choice(form, "layout", ("parts", "piano"), "layout"))


def score(form, find, settings):
    pickup = text(form, "pickup_q")
    try:
        Fraction(pickup or 0)
    except (ValueError, ZeroDivisionError) as exc:
        raise Invalid("Pickup must be a number of quarters such as 1 or 1/2") from exc
    if not isinstance(form.get("title") or "", str):
        raise Invalid("Title must be text")
    engrave = choice(form, "engrave", ("none", "pdf"), "PDF choice", "none")
    values = dict(
        score_options(form), pickup_q=pickup, qpm=number(form, "qpm", "Tempo"),
        phase_s=number(form, "phase_s", "First downbeat"),
        tempo=choice(form, "tempo", ("auto", "steady", "follow"), "tempo choice"),
        beat_tracker=choice(form, "beat_tracker", ("auto", "dsp", "beat-this", "midi"), "beat tracker"),
        quantizer=choice(form, "quantizer", ("context", "legacy"), "quantizer"),
        piano_mode=choice(form, "piano_mode", ("faithful", "balanced", "simplified"), "piano mode"),
        grid=choice(form, "grid", ("auto", "1", "1/2", "1/4", "1/8", "1/3"), "grid"),
        title=text(form, "title"),
        audio=find(form["audio"]) if form.get("audio") else None,
        beats=find(form["beats"]) if form.get("beats") else None, engrave=engrave,
        engrave_timeout=number(form, "engrave_timeout", "PDF time limit"),
        musescore=settings.get("musescore") if engrave == "pdf" else None)
    return ["score", find(form.get("performance")), *options(**values),
            *(["--reduce"] if form.get("reduce") is True else []),
            *(["--chords"] if form.get("chords") is True else []),
            *(["--pedal"] if form.get("pedal") is True else [])]


def refine(form, find, settings):
    values = dict(
        qpm=number(form, "qpm", "Tempo"),
        phase_s=number(form, "phase_s", "First downbeat"),
        meter=choice(form, "meter", METERS, "meter"),
        key=choice(form, "key", KEYS, "key"),
        piano_mode=choice(form, "piano_mode", ("faithful", "balanced", "simplified"), "piano mode"),
        max_iterations=number(form, "max_iterations", "Iterations"),
        min_improvement=number(form, "min_improvement", "Minimum improvement"),
    )
    return ["refine", find(form.get("audio")), find(form.get("performance")), *options(**values),
            *(["--chords"] if form.get("chords") is True else []),
            *(["--pedal"] if form.get("pedal") is True else [])]


def evaluate(form, find, settings):
    return ["evaluate", find(form.get("prediction")), *options(
        truth=find(form.get("truth")), latency_s=number(form, "latency_s", "Latency"),
        group_by=choice(form, "group_by", ("part",), "grouping"))]


def benchmark(form, find, settings):
    return ["benchmark", find(form.get("first")), find(form.get("second")),
            *options(truth=find(form["truth"]) if form.get("truth") else None)]


def compare_scores(form, find, settings):
    scores = form.get("scores")
    if not isinstance(scores, list) or not scores:
        raise Invalid("Choose at least one score")
    return ["compare-scores", *map(find, scores), *options(truth=find(form.get("truth")))]


def engrave(form, find, settings):
    return ["engrave", find(form.get("score")), *options(musescore=settings.get("musescore"))]


BUILD = {"transcribe": transcribe, "score": score, "refine": refine, "evaluate": evaluate,
         "benchmark": benchmark, "compare-scores": compare_scores, "engrave": engrave}


def display(argv):
    """The command as a person would type it in this computer's shell."""
    line = ["python", "-m", "scoreflow", *map(str, argv)]
    return subprocess.list2cmdline(line) if os.name == "nt" else shlex.join(line)


def find_ffmpeg():
    path = shutil.which("ffmpeg")
    return [path] if path else None


def convert(source, target):
    """FFmpeg arguments for a 48 kHz stereo WAV copy. Never overwrites and opens no network."""
    program = find_ffmpeg()
    if not program:
        raise Invalid("FFmpeg is not installed, so this file cannot be converted here")
    return program, ["-hide_banner", "-nostdin", "-n", "-protocol_whitelist", "file", "-i", source,
                     "-vn", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", target]
