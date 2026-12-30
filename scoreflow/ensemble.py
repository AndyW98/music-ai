"""Multi-model performance ensemble: cross-engine matching, confidence and error flagging.

Combines saved Scoreflow ``performance.json`` runs from multiple transcription engines
(for example Basic Pitch, dettato and Rubato) over the same audio fingerprint:
- Matches compatible notes across models using optimal assignment (±50 ms, ±50 cents)
- Assigns calibrated per-note confidence from model agreement and instrument priors
- Flags likely overtone/octave errors and cross-track stem leakage duplicates
- Preserves genuine rapid repeated notes (distinct non-overlapping reattacks)
- Retains uncertain single-model predictions for musician review
"""

from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
import statistics

import numpy as np
from scipy.optimize import linear_sum_assignment

import compare
from .transcribe import performance as build_performance

# Instrument-aware default model weights (informed by Scoreflow's empirical milestone checks).
ENGINE_WEIGHTS = {
    "piano": {"rubato": 1.35, "dettato": 1.15, "basic-pitch": 0.80},
    "drums": {"dettato": 1.40, "basic-pitch": 0.10, "rubato": 0.05},
    "vocals": {"dettato": 1.15, "basic-pitch": 1.00, "rubato": 0.40},
    "general": {"dettato": 1.20, "rubato": 1.00, "basic-pitch": 0.85},
}

ONSET_TOL_S = 0.05
PITCH_TOL_SEMITONES = 0.5
OVERTONE_INTERVALS = (12, 19, 24)  # octave, octave + fifth, two octaves


def engine_weight(engine: str, instrument: str = "general") -> float:
    table = ENGINE_WEIGHTS.get(instrument.lower(), ENGINE_WEIGHTS["general"])
    return float(table.get(engine.lower(), 1.0))


def _infer_instrument_class(part_name: str, is_drum: bool) -> str:
    if is_drum:
        return "drums"
    low = (part_name or "").lower()
    if "piano" in low or "key" in low:
        return "piano"
    if "vocal" in low or "voice" in low or "sing" in low:
        return "vocals"
    return "general"


def _match_clusters(models: list[dict], onset_tol: float = ONSET_TOL_S, pitch_tol: float = PITCH_TOL_SEMITONES):
    """Incrementally align pitched notes across models into consensus clusters."""
    # Sort models strongest-first so the primary model anchors cluster geometry.
    ordered = sorted(models, key=lambda m: -m["weight"])
    clusters: list[dict] = []

    for m_idx, model in enumerate(ordered):
        notes = [n for n in model["notes"] if not n["is_drum"]]
        if not clusters:
            for n in notes:
                clusters.append({
                    "members": [(m_idx, model, n)],
                    "start_s": float(n["start_s"]),
                    "end_s": float(n["end_s"]),
                    "pitch": float(n["pitch"]),
                })
            continue
        if not notes:
            continue

        # Build sparse-like cost matrix between existing clusters (not yet containing m_idx) and new notes.
        n_c, n_n = len(clusters), len(notes)
        BIG = 1e6
        cost = np.full((n_c, n_n), BIG, dtype=np.float64)
        c_starts = np.array([c["start_s"] for c in clusters], dtype=np.float64)
        c_pitches = np.array([c["pitch"] for c in clusters], dtype=np.float64)
        n_starts = np.array([float(n["start_s"]) for n in notes], dtype=np.float64)
        n_pitches = np.array([float(n["pitch"]) for n in notes], dtype=np.float64)

        dt = np.abs(c_starts[:, None] - n_starts[None, :])
        dp = np.abs(c_pitches[:, None] - n_pitches[None, :])
        compatible = (dt <= onset_tol) & (dp <= pitch_tol)
        # Cost combines normalized onset error + pitch error.
        ci, nj = np.nonzero(compatible)
        if len(ci):
            cost[ci, nj] = (dt[ci, nj] / onset_tol) + 0.5 * (dp[ci, nj] / pitch_tol)

        rows, cols = linear_sum_assignment(cost)
        matched_notes = set()
        for r, c in zip(rows, cols):
            if cost[r, c] < BIG:
                note = notes[c]
                clusters[r]["members"].append((m_idx, model, note))
                # Update weighted cluster centroid.
                ws = [m["weight"] for _, m, _ in clusters[r]["members"]]
                w_sum = sum(ws)
                clusters[r]["start_s"] = sum(m["weight"] * float(x["start_s"]) for _, m, x in clusters[r]["members"]) / w_sum
                clusters[r]["end_s"] = sum(m["weight"] * float(x["end_s"]) for _, m, x in clusters[r]["members"]) / w_sum
                clusters[r]["pitch"] = sum(m["weight"] * float(x["pitch"]) for _, m, x in clusters[r]["members"]) / w_sum
                matched_notes.add(c)

        for c, note in enumerate(notes):
            if c not in matched_notes:
                clusters.append({
                    "members": [(m_idx, model, note)],
                    "start_s": float(note["start_s"]),
                    "end_s": float(note["end_s"]),
                    "pitch": float(note["pitch"]),
                })
    return clusters


def _flag_overtones_and_leakage(events: list[dict]) -> None:
    """Annotate likely harmonic/octave errors and cross-track duplicate leakage without dropping genuine repeats."""
    ordered = sorted(events, key=lambda e: (e["start_s"], e["pitch"]))
    for idx, ev in enumerate(ordered):
        flags = list(ev.get("review_flags") or [])
        t0, p0, conf0 = ev["start_s"], round(ev["pitch"]), ev["confidence"]
        # Check simultaneous lower notes for harmonic/octave overtone candidates.
        for j in range(max(0, idx - 24), min(len(ordered), idx + 24)):
            if j == idx:
                continue
            other = ordered[j]
            dt = abs(other["start_s"] - t0)
            if dt > ONSET_TOL_S:
                continue
            diff = p0 - round(other["pitch"])
            # Suspect overtone/octave error when a lower-confidence single-model note sits +12/+19/+24 above a stronger note.
            if diff in OVERTONE_INTERVALS and conf0 < 0.70 and other["confidence"] >= conf0 + 0.15:
                tag = "octave_error_suspect" if diff in (12, 24) else "harmonic_overtone_suspect"
                if tag not in flags:
                    flags.append(tag)
            # Suspect cross-track leakage duplicate: identical pitch within 50 ms on a different track, overlapping.
            if (
                diff == 0
                and other["part"] != ev["part"]
                and min(ev["end_s"], other["end_s"]) > max(ev["start_s"], other["start_s"])
            ):
                if "stem_leakage_duplicate" not in flags:
                    flags.append("stem_leakage_duplicate")
        ev["review_flags"] = flags
        if "octave_error_suspect" in flags or "harmonic_overtone_suspect" in flags:
            ev["confidence"] = round(max(0.05, ev["confidence"] * 0.70), 4)


def ensemble_performances(
    paths: list[Path | str],
    instrument: str = "general",
    mode: str = "balanced",
    min_confidence: float | None = None,
) -> dict:
    """Combine two or more saved Scoreflow performance JSON files into a confidence-scored ensemble."""
    if len(paths) < 2:
        raise ValueError("Ensemble requires at least two performance JSON files")
    if mode not in ("faithful", "balanced", "strict"):
        raise ValueError(f"Unknown ensemble mode: {mode!r}")

    loaded = []
    sha256 = None
    duration_s = None
    rate = None
    source_name = None
    audio_rhythm = None

    for path in map(Path, paths):
        data = json.loads(path.read_text(encoding="utf-8"))
        fp = data.get("sha256")
        if not isinstance(fp, str) or not fp:
            raise ValueError(f"Missing audio sha256 fingerprint in {path.name}")
        if sha256 is None:
            sha256 = fp
            duration_s = data.get("duration_s")
            rate = data.get("rate")
            source_name = data.get("source") or path.name
        elif fp != sha256:
            raise ValueError(f"Audio fingerprints differ between {Path(paths[0]).name} and {path.name}")
        if audio_rhythm is None and isinstance(data.get("audio_rhythm"), dict):
            audio_rhythm = data["audio_rhythm"]
        engine = str(data.get("engine") or path.stem)
        loaded.append({
            "path": path,
            "engine": engine,
            "weight": engine_weight(engine, instrument),
            "notes": data.get("notes") or [],
            "data": data,
        })

    total_weight = sum(m["weight"] for m in loaded)
    clusters = _match_clusters(loaded)

    all_events = []
    for cl in clusters:
        members = cl["members"]
        w_agree = sum(m["weight"] for _, m, _ in members)
        base_conf = w_agree / max(total_weight, 1e-9)
        # Boost slightly when >= 2 distinct models agree on both pitch and timing.
        n_models = len({m_idx for m_idx, _, _ in members})
        if n_models >= 2:
            onset_spread = float(np.std([float(n["start_s"]) for _, _, n in members]))
            timing_factor = max(0.85, 1.0 - onset_spread / 0.05 * 0.15)
            conf = min(0.99, (0.35 + 0.65 * base_conf) * timing_factor)
        else:
            # Single-model prediction: confidence reflects relative engine strength, capped below consensus.
            conf = min(0.65, 0.25 + 0.45 * base_conf)

        # Pick part name from highest-weight contributing model.
        primary = max(members, key=lambda item: item[1]["weight"])
        part_name = str(primary[2].get("part") or "Ensemble")
        program = int(primary[2].get("program") or 0)
        velocity = int(round(statistics.median(int(n["velocity"]) for _, _, n in members)))
        start_s = float(cl["start_s"])
        end_s = max(start_s + 0.03, float(cl["end_s"]))
        all_events.append({
            "start_s": round(start_s, 5),
            "end_s": round(end_s, 5),
            "pitch": round(float(cl["pitch"]), 4),
            "velocity": max(1, min(127, velocity)),
            "part": part_name,
            "program": program,
            "is_drum": False,
            "confidence": round(float(conf), 4),
            "models": sorted({m["engine"] for _, m, _ in members}),
            "agreement_count": n_models,
            "review_flags": [] if n_models >= 2 else ["single_model"],
        })

    # Include drum tracks from drum-capable models (prefer dettato).
    drum_models = sorted(
        [m for m in loaded if any(n.get("is_drum") for n in m["notes"])],
        key=lambda m: -engine_weight(m["engine"], "drums"),
    )
    if drum_models:
        best_drum = drum_models[0]
        for n in best_drum["notes"]:
            if n.get("is_drum"):
                all_events.append({
                    "start_s": float(n["start_s"]),
                    "end_s": float(n["end_s"]),
                    "pitch": float(n["pitch"]),
                    "velocity": int(n["velocity"]),
                    "part": str(n.get("part") or "Drums"),
                    "program": 0,
                    "is_drum": True,
                    "confidence": 0.75,
                    "models": [best_drum["engine"]],
                    "agreement_count": 1,
                    "review_flags": [],
                })

    _flag_overtones_and_leakage([e for e in all_events if not e["is_drum"]])

    threshold = min_confidence
    if threshold is None:
        threshold = {"faithful": 0.0, "balanced": 0.35, "strict": 0.65}[mode]

    kept, uncertain = [], []
    # Deduplicate stem-leakage copies in balanced/strict modes while preserving genuine repeated notes.
    seen_leak = set()
    for ev in sorted(all_events, key=lambda e: (e["start_s"], -e["confidence"], e["pitch"])):
        if (
            mode in ("balanced", "strict")
            and "stem_leakage_duplicate" in ev["review_flags"]
        ):
            bucket = (round(ev["start_s"] / 0.05), round(ev["pitch"]))
            if bucket in seen_leak:
                uncertain.append(ev)
                continue
            seen_leak.add(bucket)
        if ev["confidence"] >= threshold:
            kept.append(ev)
        else:
            uncertain.append(ev)

    # Assign contiguous track indices and IDs compatible with Scoreflow's performance.json schema.
    part_tracks: dict[tuple[str, bool], int] = {}
    formatted = []
    for idx, ev in enumerate(sorted(kept, key=lambda e: (e["start_s"], e["pitch"]))):
        key = (ev["part"], ev["is_drum"])
        if key not in part_tracks:
            part_tracks[key] = len(part_tracks)
        formatted.append({
            "id": idx,
            "track": part_tracks[key],
            "part": ev["part"],
            "program": ev["program"],
            "is_drum": ev["is_drum"],
            "start_s": ev["start_s"],
            "end_s": ev["end_s"],
            "pitch": ev["pitch"],
            "velocity": ev["velocity"],
            "confidence": ev["confidence"],
            "models": ev["models"],
            "review_flags": ev["review_flags"],
        })

    stats = {
        "input_models": [{"engine": m["engine"], "file": m["path"].name, "weight": m["weight"]} for m in loaded],
        "instrument": instrument,
        "mode": mode,
        "threshold": threshold,
        "total_clusters": len(clusters),
        "kept_notes": len(formatted),
        "uncertain_notes": len(uncertain),
        "consensus_notes": sum(1 for e in formatted if len(e["models"]) >= 2),
        "octave_suspects": sum(1 for e in all_events if "octave_error_suspect" in e["review_flags"]),
        "overtone_suspects": sum(1 for e in all_events if "harmonic_overtone_suspect" in e["review_flags"]),
        "leakage_duplicates": sum(1 for e in all_events if "stem_leakage_duplicate" in e["review_flags"]),
        "mean_confidence": round(float(np.mean([e["confidence"] for e in formatted])), 4) if formatted else 0.0,
    }

    payload = {
        "engine": "ensemble",
        "source": source_name,
        "sha256": sha256,
        "duration_s": duration_s,
        "rate": rate,
        "device": "cpu",
        "notes": formatted,
        "uncertain_notes": uncertain,
        "info": stats,
    }
    if audio_rhythm is not None:
        payload["audio_rhythm"] = audio_rhythm
    return payload


def write_ensemble(
    paths: list[Path | str],
    output: Path | str = Path("outputs"),
    instrument: str = "general",
    mode: str = "balanced",
    min_confidence: float | None = None,
) -> Path:
    """Run ensemble fusion and write performance.json, performance.mid and ensemble-report.md."""
    payload = ensemble_performances(paths, instrument=instrument, mode=mode, min_confidence=min_confidence)
    folder = compare.new_folder(Path(output), "ensemble-")
    # Build MIDI from kept notes.
    by_track = defaultdict(list)
    meta_track = {}
    for n in payload["notes"]:
        by_track[n["track"]].append((n["start_s"], n["end_s"], n["pitch"], n["velocity"]))
        meta_track[n["track"]] = (n["part"], n["program"], n["is_drum"])
    tracks = [(*meta_track[t], rows) for t, rows in sorted(by_track.items())]
    midi, _ = build_performance(tracks)
    midi.write(str(folder / "performance.mid"))
    perf_path = folder / "performance.json"
    perf_path.write_text(json.dumps(payload, indent=2, allow_nan=False), encoding="utf-8")

    st = payload["info"]
    lines = [
        "# Multi-model ensemble report",
        "",
        f"Source: `{payload['source']}` | Mode: `{st['mode']}` | Instrument: `{st['instrument']}`",
        "",
        "## Models combined",
        "",
        "| Engine | File | Weight |", "|---|---|---:|",
        *(f"| {m['engine']} | {m['file']} | {m['weight']:.2f} |" for m in st["input_models"]),
        "",
        "## Summary",
        "",
        f"- Kept notes: {st['kept_notes']} (consensus across ≥2 models: {st['consensus_notes']}, mean confidence: {st['mean_confidence']:.1%})",
        f"- Uncertain notes retained for review: {st['uncertain_notes']}",
        f"- Suspected octave errors: {st['octave_suspects']} | Suspected harmonic overtones: {st['overtone_suspects']}",
        f"- Suspected cross-track leakage duplicates: {st['leakage_duplicates']}",
    ]
    (folder / "ensemble-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return perf_path
