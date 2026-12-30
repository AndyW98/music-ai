"""Local performance transcription. Optional model imports stay inside the worker."""

import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time

import pretty_midi
import soundfile as sf

from . import rubato
from .doctor import inspect_device
from .stems import check_stems, find_stems, find_studio_group
from .studio import KEY, Studio


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def peak_memory():
    """Process lifetime high-water mark, including model loading."""
    if sys.platform == "win32":
        import ctypes as c
        from ctypes import wintypes

        class Counters(c.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD),
                        ("peak", c.c_size_t), ("rest", c.c_size_t * 7)]

        counters = Counters()
        counters.cb = c.sizeof(counters)
        if c.windll.psapi.GetProcessMemoryInfo(c.c_void_p(-1), c.byref(counters), counters.cb):
            return counters.peak
        return None
    import resource
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return rss if sys.platform == "darwin" else rss * 1024


def load_engine(engine, device, models_dir):
    if engine == "basic-pitch":
        if device == "cuda":
            raise ValueError("Basic Pitch baseline uses CPU")
        import onnxruntime
        from basic_pitch import FilenameSuffix, build_icassp_2022_model_path
        from basic_pitch.inference import Model, predict

        path = Path(build_icassp_2022_model_path(FilenameSuffix.onnx))
        model = Model(path)

        def infer(audio):
            _, _, rows = predict(str(audio), model, onset_threshold=.5,
                                 frame_threshold=.3, minimum_note_length=58)
            notes = [(a, b, p, max(1, min(127, round(127 * float(v)))))
                     for a, b, p, v, _ in rows]
            return [("Basic Pitch", 0, False, notes)], {}

        return infer, {"device": "cpu", "version": version("basic-pitch"),
                       "onnxruntime": onnxruntime.__version__, "weights": {path.name: digest(path)}}

    if models_dir is None:
        raise ValueError("dettato requires --models-dir with four local model directories")
    root = Path(models_dir).resolve()
    hashes = {}
    for name in ("dettato", "dettato-evidence", "dettato-grouper", "dettato-drums"):
        for filename in ("config.json", "model.safetensors"):
            hashes[f"{name}/{filename}"] = digest(root / name / filename)
    import torch
    info = inspect_device(device)
    if device == "cuda" and info["selected"] != "cuda":
        raise ValueError(info["reason"])
    old = {key: os.environ.get(key) for key in ("DETTATO_WEIGHTS", "HF_HUB_OFFLINE")}
    try:
        os.environ["DETTATO_WEIGHTS"] = str(root)
        os.environ["HF_HUB_OFFLINE"] = "1"
        from dettato import Dettato
        model = Dettato.from_pretrained(info["selected"])
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def infer(audio):
        result = model.transcribe(str(audio))
        return [(t.name, t.program, t.is_drum, t.notes) for t in result.tracks], result.info

    return infer, {"version": version("dettato"), "torch": torch.__version__, "device": info["selected"],
                   "device_info": info, "weights": hashes}


def performance(tracks):
    midi = pretty_midi.PrettyMIDI(resolution=960)
    events = []
    for index, (name, program, drum, rows) in enumerate(tracks):
        part = pretty_midi.Instrument(0 if drum else int(program), is_drum=drum, name=name)
        for start, end, pitch, velocity in rows:
            start, end = float(start), float(end)
            if not 0 <= start < end < float("inf") or not 0 <= pitch <= 127:
                raise ValueError("Invalid model note")
            part.notes.append(pretty_midi.Note(int(velocity), round(float(pitch)), start, end))
            events.append(dict(id=len(events), track=index, part=name, program=part.program,
                               is_drum=drum, start_s=start, end_s=end, pitch=float(pitch),
                               velocity=int(velocity)))
        midi.instruments.append(part)
    return midi, sorted(events, key=lambda e: e["start_s"])


def run(audio, folder, infer, engine, metadata):
    source = sf.info(audio)
    if not source.frames:
        raise ValueError("Empty audio")
    fingerprint = digest(audio)
    # Rubato runs in another process, so its GPU use is not visible here.
    measured = metadata["device"] == "cuda" and engine != "rubato"
    if measured:
        import torch
        torch.cuda.reset_peak_memory_stats()
    start = time.perf_counter()
    tracks, info = infer(audio)
    elapsed = time.perf_counter() - start
    files = info.pop("files", {})
    midi, events = performance(tracks)
    audio_rhythm = None
    try:
        from .audio_rhythm import analyze_audio
        audio_rhythm = analyze_audio(audio)
    except (OSError, ValueError):
        audio_rhythm = None
    data = dict(dict(engine=engine, source=audio.name, sha256=fingerprint, duration_s=source.duration,
                rate=source.samplerate, inference_s=elapsed, peak_process_bytes=peak_memory(),
                notes=events, info=info), **metadata)
    if audio_rhythm is not None:
        data["audio_rhythm"] = audio_rhythm
    if measured:
        data["peak_cuda_bytes"] = torch.cuda.max_memory_allocated()
    folder.mkdir(parents=True, exist_ok=False)
    midi.write(str(folder / "performance.mid"))
    for name, content in files.items():
        (folder / name).write_bytes(content)
    path = folder / "performance.json"
    path.write_text(json.dumps(data, allow_nan=False, indent=2), encoding="utf-8")
    return path


def cut(source, target, start_s, end_s):
    rate = sf.info(source).samplerate
    samples, _ = sf.read(source, start=round(start_s * rate), stop=round(end_s * rate),
                         dtype="float32")
    sf.write(target, samples, rate, subtype="FLOAT")
    return target


def each_stem(infer, stems):
    """Run one engine over every stem and name its tracks after the stem."""
    def combined(audio):
        tracks, info = [], {}
        for stem, path in stems.items():
            found, info[stem] = infer(path)
            if stem.lower() == "vocals":
                # An engine may hear one singer as several instruments.
                sung = [track for track in found if not track[2]]
                if sung:
                    notes = sorted(note for track in sung for note in track[3])
                    tracks.append((stem, sung[0][1], False, notes))
                tracks += [(f"{stem} {name}", *rest) for name, *rest in found if rest[1]]
                continue
            tracks += [(stem if len(found) == 1 else f"{stem} {name}", program, drum, notes)
                       for name, program, drum, notes in found]
        return tracks, info
    return combined


def named(infer, name):
    """Give the only part of a recording the name of its instrument."""
    def renamed(audio):
        tracks, info = infer(audio)
        return ([(name, *tracks[0][1:])] if len(tracks) == 1 else tracks), info
    return renamed


def transcribe_audio(args):
    with tempfile.TemporaryDirectory(prefix="scoreflow-", ignore_cleanup_errors=True) as spare:
        return transcribe_in(args, Path(spare))


def transcribe_in(args, spare):
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", args.run) or args.run.endswith("."):
        raise ValueError("Use a simple run name without path separators")
    root = Path("runs") / args.run
    if root.exists():
        raise ValueError(f"Run already exists ({root})")
    source = sf.info(args.audio)
    end = args.end_s if args.end_s is not None else source.duration
    if not 0 <= args.start_s < end <= source.duration:
        raise ValueError("Expected 0 <= start < end <= audio duration")
    start_frame = round(args.start_s * source.samplerate)
    stop_frame = round(end * source.samplerate)
    if stop_frame <= start_frame:
        raise ValueError("Selected range is shorter than one sample")
    stems, separation = {}, None
    if args.engine == "rubato" and args.separation != "none":
        raise ValueError("rubato reads solo piano. Use --separation none")
    if args.stems_dir is not None and args.separation != "stems":
        raise ValueError("--stems-dir requires --separation stems")
    if args.studio_model and args.separation != "studio":
        raise ValueError("--studio-model requires --separation studio")
    if args.studio_model and args.studio_group:
        raise ValueError("Use --studio-model or --studio-group, not both")
    keep = [name.strip().lower() for name in (args.keep_stems or "").split(",") if name.strip()]
    if keep and args.separation == "none":
        raise ValueError("--keep-stems requires separated stems")
    cropped = bool(start_frame) or stop_frame != source.frames
    if args.separation != "none":
        if args.studio_model:
            # Studio only gets the chosen excerpt, so its stems start at zero.
            sent = cut(args.audio, spare / "excerpt.wav", args.start_s, end) if cropped else args.audio
            (spare / "stems").mkdir()
            stems, group = Studio(args.studio_url, os.environ.get(KEY)).separate(
                sent, args.studio_model, spare / "stems")
        elif args.separation == "studio":
            stems = find_studio_group(args.studio_dir, args.studio_group)
        elif args.stems_dir is None:
            raise ValueError("--separation stems requires --stems-dir")
        else:
            stems = find_stems(args.stems_dir)
        if args.studio_model:
            separation = check_stems(sent, stems, 0, sf.info(sent).duration)
            separation |= {"studio_group": group, "studio_model": args.studio_model}
        else:
            separation = check_stems(args.audio, stems, args.start_s, end)
        if args.studio_group and args.separation == "studio":
            separation["studio_group"] = args.studio_group
        separation["sha256"] = {name: digest(path) for name, path in stems.items()}
        # Basic Pitch has no percussion output and hears pitches in drum hits.
        there = {n.lower() for n in stems}
        # vocals,piano/other means vocals, and the piano or else the other stem.
        found = [next((k for k in choice.split("/") if k in there), None) for choice in keep]
        if missing := [choice for choice, name in zip(keep, found) if not name]:
            raise ValueError(f"No stem named {', '.join(missing)}. There are {', '.join(stems)}")
        keep = found
        skipped = [n for n in stems if args.engine == "basic-pitch" and n.lower() == "drums"
                   or keep and n.lower() not in keep]
        separation["skipped"] = skipped
        stems = {name: path for name, path in stems.items() if name not in skipped}
        if not stems:
            raise ValueError("No pitched stems to transcribe")
    started = time.perf_counter()
    if args.engine == "rubato":
        infer, metadata = rubato.load(args.worker, args.models_dir, args.device, digest)
    else:
        infer, metadata = load_engine(args.engine, args.device, args.models_dir)
    metadata["load_s"] = time.perf_counter() - started
    original = {"name": args.audio.name, "sha256": digest(args.audio),
                "start_s": start_frame / source.samplerate,
                "end_s": stop_frame / source.samplerate}
    metadata["original"] = original
    if separation:
        metadata["separation"] = separation
    root.mkdir(parents=True, exist_ok=False)
    audio = args.audio
    if args.studio_model:
        shutil.copytree(spare / "stems", root / "stems")
        stems = {name: root / "stems" / path.name for name, path in stems.items()}
    if cropped:
        audio = root / "excerpt.wav"
        cut(args.audio, audio, args.start_s, end)
        if stems and not args.studio_model:
            (root / "stems").mkdir()
            stems = {name: cut(path, root / "stems" / f"{name}.wav", args.start_s, end)
                     for name, path in stems.items()}
    folder = root / "pass-001"

    def wrap(infer):
        if stems:
            return each_stem(infer, stems)
        return named(infer, args.part_name) if args.part_name else infer

    try:
        return run(audio, folder, wrap(infer), args.engine, metadata)
    except RuntimeError as exc:
        if args.device != "auto" or metadata["device"] != "cuda" or folder.exists():
            raise
        reason = str(exc)
    del infer
    started = time.perf_counter()
    infer, metadata = load_engine(args.engine, "cpu", args.models_dir)
    metadata.update(original=original, fallback_reason=reason, load_s=time.perf_counter() - started)
    if separation:
        metadata["separation"] = separation
    return run(audio, folder, wrap(infer), args.engine, metadata)
