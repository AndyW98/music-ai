"""Find runs, passes and scores on disk. Reads only, never writes."""

import json

SKETCH_COLUMNS = 200


def read_json(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("expected an object")
    return data


def list_files(folder, root):
    return [dict(name=p.name, path=p.relative_to(root).as_posix(), bytes=p.stat().st_size)
            for p in sorted(folder.iterdir()) if p.is_file()]


def folders(parent, prefix=""):
    if not parent.is_dir():
        return []
    return sorted(p for p in parent.iterdir() if p.is_dir() and p.name.startswith(prefix))


def sketch(notes):
    """Outline of the pitched notes as [position from 0 to 1, pitch] points."""
    pitched = [n for n in notes if not n["is_drum"]]
    end = max((n["end_s"] for n in pitched), default=0) or 1
    cells = {(int(n["start_s"] / end * SKETCH_COLUMNS), round(n["pitch"])) for n in pitched}
    return [[column / SKETCH_COLUMNS, pitch] for column, pitch in sorted(cells)]


def summarize(path):
    data = read_json(path)
    notes = data["notes"]
    return dict(engine=data.get("engine"), device=data.get("device"), source=data.get("source"),
                duration_s=data.get("duration_s"), notes=len(notes),
                parts=list(dict.fromkeys(n["part"] for n in notes)), sketch=sketch(notes))


class Runs:
    def __init__(self, root):
        self.root = root
        self.known = {}  # summaries by path, reread when the file changes

    def summary(self, path):
        stat = path.stat()
        stamp = stat.st_mtime_ns, stat.st_size
        if self.known.get(path, (None,))[0] != stamp:
            self.known[path] = stamp, summarize(path)
        return self.known[path][1]

    def score(self, folder):
        found = dict(name=folder.name, files=list_files(folder, self.root),
                     pdf=(folder / "score.pdf").is_file())
        try:
            data = read_json(folder / "score.json")
            rhythm = data["rhythm"]
            found |= {name: rhythm.get(name) for name in
                      ("qpm", "phase_s", "meter", "key", "pickup_q", "bars", "tempo_followed",
                       "confidence", "tempo_candidates")}
            found |= dict(
                title=data.get("title"),
                review=data.get("review") or [],
                measure_confidence=data.get("measure_confidence") or [],
                harmony=data.get("harmony"),
                piano=data.get("piano"),
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            found["error"] = f"score.json is missing or damaged ({exc})"
        return found

    def one_pass(self, folder):
        found = dict(name=folder.name, files=list_files(folder, self.root),
                     pdfs=[f for made in folders(folder, "pdf-") for f in list_files(made, self.root)],
                     scores=[self.score(f) for f in folders(folder, "score-")])
        try:
            found |= self.summary(folder / "performance.json")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            found["error"] = f"performance.json is missing or damaged ({exc})"
        return found

    def detail(self, folder):
        """One pass with its notes as [id, track, start, end, pitch, velocity, confidence] rows."""
        found = self.one_pass(folder)
        if "error" in found:
            return found
        data = read_json(folder / "performance.json")
        tracks = {}
        for n in data["notes"]:
            t = tracks.setdefault(n["track"], dict(track=n["track"], part=n["part"], notes=0,
                                  is_drum=n["is_drum"], program=n.get("program"),
                                  low=n["pitch"], high=n["pitch"]))
            t["notes"] += 1
            t["low"], t["high"] = min(t["low"], n["pitch"]), max(t["high"], n["pitch"])
        info = data.get("info")
        plain = {k: v for k, v in (info if isinstance(info, dict) else {}).items()
                 if isinstance(v, (str, int, float))}
        facts = {k: data.get(k) for k in ("version", "inference_s", "load_s", "peak_process_bytes",
                                          "peak_cuda_bytes", "fallback_reason", "original",
                                          "separation")}
        return found | dict(facts=facts, info=plain, tracks=sorted(tracks.values(), key=lambda t: t["track"]),
                            rows=[[n["id"], n["track"], round(n["start_s"], 4), round(n["end_s"], 4),
                                   n["pitch"], n["velocity"],
                                   round(float(n.get("confidence", 1.0)), 3)] for n in data["notes"]])

    def outputs(self):
        """Report folders under outputs/, newest first."""
        found = []
        for folder in folders(self.root / "outputs"):
            kind, dash, _ = folder.name.rpartition("-")
            if dash:
                found.append(dict(name=folder.name, kind=kind, files=list_files(folder, self.root),
                                  modified=folder.stat().st_mtime))
        return sorted(found, key=lambda o: -o["modified"])[:200]

    def uploads(self):
        found = [p for p in (self.root / "work" / "uploads").glob("*/*")
                 if p.is_file() and p.suffix != ".part"]
        found.sort(key=lambda p: -p.stat().st_mtime)
        return [dict(name=p.name, path=p.relative_to(self.root).as_posix(), bytes=p.stat().st_size)
                for p in found]

    def list(self):
        """Every folder under runs/, newest first, including unfinished ones."""
        found = []
        for folder in folders(self.root / "runs"):
            try:
                passes = [self.one_pass(f) for f in folders(folder, "pass-")]
                times = [p.stat().st_mtime for p in folder.glob("pass-*/performance.json")]
                found.append(dict(name=folder.name, passes=passes,
                                  modified=max(times, default=folder.stat().st_mtime),
                                  incomplete=all("error" in p for p in passes)))
            except OSError as exc:
                # A folder can change while it is read.
                found.append(dict(name=folder.name, passes=[], modified=0, incomplete=True,
                                  error=str(exc)))
        return sorted(found, key=lambda run: -run["modified"])
