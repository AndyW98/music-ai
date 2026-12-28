"""Local checks only. Never trigger model acquisition."""

import hashlib
from importlib import import_module, metadata
from pathlib import Path
import platform
import shutil
import subprocess


def inspect_device(device):
    if device == "cpu":
        return {"selected": "cpu"}
    try:
        import torch
        if not torch.cuda.is_available():
            return {"selected": "cpu", "reason": "CUDA unavailable"}
        value = torch.ones(1, device="cuda").add(1).item()
        if value != 2:
            raise RuntimeError("Unexpected CUDA arithmetic result")
        free, total = torch.cuda.mem_get_info()
        return {"selected": "cuda", "gpu": torch.cuda.get_device_name(),
                "architectures": torch.cuda.get_arch_list(),
                "capability": torch.cuda.get_device_capability(),
                "free_bytes": free, "total_bytes": total}
    except (ImportError, OSError, RuntimeError, AssertionError) as exc:
        return {"selected": "cpu", "reason": str(exc)}


def inspect_environment(device, models_dir):
    versions, errors = {}, []
    for module in ("numpy", "scipy", "soundfile", "pyloudnorm", "mir_eval", "pretty_midi"):
        try:
            import_module(module)
            versions[module] = metadata.version(module)
        except (ImportError, OSError, ValueError, RuntimeError) as exc:
            errors.append(f"{module} failed to load ({exc})")
    for package in ("torch", "basic-pitch", "onnxruntime", "dettato"):
        try:
            versions[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            versions[package] = None
    cuda = inspect_device(device)
    if device == "cuda" and cuda["selected"] != "cuda":
        errors.append("Requested CUDA device unavailable")
    models = {}
    if models_dir is not None:
        if not models_dir.is_dir():
            errors.append("Model directory unavailable")
        else:
            for path in sorted(models_dir.rglob("*")):
                if path.is_file() and path.suffix.lower() in {
                    ".ckpt", ".safetensors", ".onnx", ".pt", ".pth", ".bin"
                }:
                    with path.open("rb") as stream:
                        models[str(path.relative_to(models_dir))] = hashlib.file_digest(
                            stream, "sha256").hexdigest()
    muse = shutil.which("MuseScore4") or shutil.which("mscore")
    standard = Path("C:/Program Files/MuseScore 4/bin/MuseScore4.exe")
    if not muse and standard.is_file():
        muse = str(standard)
    return {"python": platform.python_version(), "packages": versions,
            "device": cuda, "models_sha256": models, "ffmpeg": shutil.which("ffmpeg"),
            "musescore": muse, "errors": errors}


def probe_pdf(executable, output):
    import compare
    folder = compare.new_folder(output, "engraving-")
    source = folder / "control.musicxml"
    pdf = folder / "control.pdf"
    source.write_text("""<score-partwise version="4.0">
<part-list><score-part id="P1"><part-name>Control</part-name></score-part></part-list>
<part id="P1"><measure number="1"><attributes><divisions>1</divisions>
<time><beats>4</beats><beat-type>4</beat-type></time></attributes>
<note><rest/><duration>4</duration><type>whole</type></note>
</measure></part></score-part>""", encoding="utf-8")
    subprocess.run([executable, "-o", str(pdf.resolve()), str(source.resolve())],
                   check=True, timeout=45, capture_output=True)
    data = pdf.read_bytes()
    if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-1024:]:
        raise ValueError("Incomplete PDF export")
    return str(pdf)
