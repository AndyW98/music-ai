"""Export a PDF with a local MuseScore."""

import os
from pathlib import Path
import shutil
import subprocess
import sys

NAMES = ("MuseScore4", "mscore", "musescore", "mscore4portable", "mscore3", "musescore3")
INSTALLED = ("C:/Program Files/MuseScore 4/bin/MuseScore4.exe",
             "/Applications/MuseScore 4.app/Contents/MacOS/mscore")


# MuseScore 4's code for a score it cannot load. Only Windows keeps more than one byte of it.
CANNOT_READ = (1320, 1320 % 256)


def find_musescore(path=None):
    """Return an executable path, or None when nothing is installed."""
    if path:
        return str(Path(path).resolve(strict=True))
    return (next(filter(None, map(shutil.which, NAMES)), None)
            or next((p for p in INSTALLED if Path(p).is_file()), None))


def engrave_score(source, musescore, output, timeout):
    """Make a PDF from an existing MusicXML file in a new pdf-NNN folder."""
    from .score import next_folder
    if not source.is_file():
        raise ValueError(f"No score at {source}")
    executable = find_musescore(musescore)
    if not executable:
        raise ValueError("MuseScore not found. Pass its path with --musescore")
    folder = next_folder(output or source.parent, "pdf-")
    try:
        return export_pdf(executable, source, folder / f"{source.stem}.pdf", timeout)
    except (OSError, ValueError, subprocess.SubprocessError):
        folder.rmdir()
        raise


def export_pdf(executable, source, pdf, timeout):
    """Write ``pdf``, or raise and leave no partial file behind."""
    env = dict(os.environ)
    if sys.platform.startswith("linux") and not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        env.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        subprocess.run([executable, "-o", str(pdf.resolve()), str(source.resolve())],
                       check=True, timeout=timeout, capture_output=True, env=env)
        data = pdf.read_bytes()
        if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-1024:]:
            raise ValueError("Incomplete PDF export")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        pdf.unlink(missing_ok=True)
        if getattr(exc, "returncode", None) in CANNOT_READ:
            raise ValueError(f"MuseScore could not read {source.name}. "
                             "Opening it in MuseScore shows the reason") from exc
        raise
    return pdf
