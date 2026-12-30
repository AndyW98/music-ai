"""Reproducible end-to-end benchmarking and evaluation suite for real-world datasets.

Measures performance transcription accuracy (pitch/onset/offset F1, missing/phantom notes,
octave errors), rhythmic accuracy (beat/downbeat F1, meter and tempo accuracy),
written-score notation accuracy (rhythm, duration, bar placement, staff, enharmonic spelling,
estimated edits per 100 notes), and runtime/memory cost, while strictly separating
development (`dev`) and held-out (`held_out`) compositions.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from random import Random
import tempfile
import time
from types import SimpleNamespace

import mir_eval
import numpy as np
import soundfile as sf

import compare
from .audio_rhythm import analyze_audio
from .benchmark import count_duplicates
from .evaluate import load_events
from .export import write_score
from .notation import quantize
from .score import load_performance
from .scorediff import compare_scores
from .transcribe import peak_memory

# Verified dataset catalog with primary-source licensing and reference-modality details.
DATASET_CATALOG = {
    "ASAP": {
        "full_name": "Aligned Scores and Performances (ASAP) v1.1",
        "license": "CC BY-NC-SA 4.0 (audio sourced from MAESTRO v2.0.0, also CC BY-NC-SA 4.0)",
        "commercial_use": False,
        "modalities": ["audio", "performance_midi", "score_musicxml", "score_midi", "beats", "downbeats", "time_signatures", "key_signatures"],
        "instrumentation": "Solo classical piano (222 scores, 1,067 MIDI performances, 519 audio performances)",
        "recommended_role": "Primary end-to-end audio-to-sheet-music benchmark (beats, meter, downbeats, rhythm, staff, spelling, edits/100)",
        "split_key": "(composer, title)",
        "url": "https://github.com/fosfrancesco/asap-dataset",
        "citation": "Foscarin et al., ISMIR 2020",
    },
    "MAESTRO": {
        "full_name": "MAESTRO v3.0.0 (MIDI and Audio Edited for Synchronous TRacks and Organization)",
        "license": "CC BY-NC-SA 4.0",
        "commercial_use": False,
        "modalities": ["audio", "performance_midi", "sustain_pedal"],
        "instrumentation": "Solo classical piano (~200 hours, 1,276 Disklavier performances, ~3 ms alignment)",
        "recommended_role": "Performance MIDI transcription accuracy, offset/sustain pedal evaluation, speed/memory benchmarking (no written scores)",
        "split_key": "official train/validation/test split (composition-disjoint)",
        "url": "https://magenta.withgoogle.com/datasets/maestro",
        "citation": "Hawthorne et al., ICLR 2019",
    },
    "MAPS": {
        "full_name": "MAPS (MIDI Aligned Piano Sounds)",
        "license": "Non-commercial research use only",
        "commercial_use": False,
        "modalities": ["audio", "performance_midi"],
        "instrumentation": "Solo piano (270 complete pieces: 60 real Disklavier ENSTDkCl/ENSTDkAm + 210 synthetic)",
        "recommended_role": "Classic solo piano performance MIDI comparison (use ENSTDkCl/ENSTDkAm real recordings as held-out test set; no written scores)",
        "split_key": "ENSTDkCl/ENSTDkAm held-out real piano subset",
        "url": "https://adasp.telecom-paris.fr/resources/2010-07-08-maps-database/",
        "citation": "Emiya et al., IEEE TASLP 2010",
    },
    "MusicNet": {
        "full_name": "MusicNet (v1.0 / Zenodo 5120004)",
        "license": "CC BY 4.0 (underlying recordings Creative Commons / Public Domain)",
        "commercial_use": True,
        "modalities": ["audio", "note_csv", "reference_midi", "metrical_positions"],
        "instrumentation": "Classical solo and chamber ensembles (330 recordings, 34 hours, 10 composers, 11 instruments)",
        "recommended_role": "Multi-instrument acoustic chamber transcription benchmark (note ~4% DTW label error; MusicNet-EM refines onset alignment to ~32 ms)",
        "split_key": "official train/test recording split",
        "url": "https://zenodo.org/records/5120004",
        "citation": "Thickstun et al., ICLR 2017",
    },
    "GiantMIDI-Piano": {
        "full_name": "GiantMIDI-Piano",
        "license": "CC BY 4.0 (MIDI); audio not redistributed (YouTube provenance)",
        "commercial_use": True,
        "modalities": ["machine_transcribed_midi"],
        "instrumentation": "Solo classical piano (10,855 machine-transcribed MIDI files)",
        "recommended_role": "Symbolic corpus analysis only — NOT independent ground truth because MIDI labels are model-transcribed and lack verified written scores",
        "split_key": "composer/work",
        "url": "https://github.com/bytedance/GiantMIDI-Piano",
        "citation": "Kong et al., 2020 (arXiv:2010.07061)",
    },
    "Slakh2100": {
        "full_name": "Slakh2100 (Synthesized Lakh Dataset)",
        "license": "CC BY 4.0",
        "commercial_use": True,
        "modalities": ["audio_mix", "audio_stems", "multi_track_midi"],
        "instrumentation": "Multi-instrument synthesized mixes (2,100 tracks, 145 hours, 34 instrument classes including piano, bass, guitar, drums)",
        "recommended_role": "Multi-instrument transcription, cross-track duplicate/leakage testing and stem separation benchmarking (synthesized audio, no written MusicXML)",
        "split_key": "official train/validation/test directories",
        "url": "http://www.slakh.com/",
        "citation": "Manilow et al., WASPAA 2019",
    },
}


def validate_manifest(manifest: dict) -> dict:
    """Validate manifest structure and enforce strict composition separation between dev and held_out."""
    if not isinstance(manifest, dict) or not isinstance(manifest.get("entries"), list):
        raise ValueError("Manifest must be a JSON object with an 'entries' list")
    seen_ids = set()
    pieces_by_split: dict[str, set[str]] = {"dev": set(), "held_out": set()}
    for idx, entry in enumerate(manifest["entries"]):
        if not isinstance(entry, dict):
            raise ValueError(f"Manifest entry {idx} must be an object")
        item_id = str(entry.get("id") or "").strip()
        if not item_id:
            raise ValueError(f"Manifest entry {idx} is missing a non-empty 'id'")
        if item_id in seen_ids:
            raise ValueError(f"Duplicate manifest entry id: {item_id}")
        seen_ids.add(item_id)
        split = entry.get("split")
        if split not in ("dev", "held_out"):
            raise ValueError(f"Entry {item_id!r} split must be 'dev' or 'held_out' (got {split!r})")
        piece_id = str(entry.get("piece_id") or item_id).strip()
        pieces_by_split[split].add(piece_id)
    overlap = sorted(pieces_by_split["dev"] & pieces_by_split["held_out"])
    if overlap:
        sample = ", ".join(overlap[:5])
        raise ValueError(
            f"Data leakage detected: {len(overlap)} piece_id(s) appear in both dev and held_out ({sample})"
        )
    return manifest


def load_manifest(path: Path | str) -> dict:
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    validate_manifest(data)
    base = path.parent
    # Resolve relative paths against manifest parent directory.
    path_fields = ("audio", "performance_truth", "score_truth", "beats_truth", "performance_pred", "score_pred")
    resolved_entries = []
    for entry in data["entries"]:
        item = dict(entry)
        for field in path_fields:
            raw = item.get(field)
            if raw:
                p = Path(raw)
                item[field] = str(p if p.is_absolute() else (base / p))
        resolved_entries.append(item)
    return {**data, "entries": resolved_entries}


def _assign_piece_splits(piece_ids: list[str], held_out_ratio: float = 0.3, seed: int = 42) -> dict[str, str]:
    """Deterministic piece-level dev/held_out split with zero composition leakage."""
    unique = sorted(set(piece_ids))
    rng = Random(seed)
    rng.shuffle(unique)
    n_held = max(1, round(len(unique) * held_out_ratio)) if len(unique) > 1 else 0
    held_set = set(unique[:n_held])
    return {pid: ("held_out" if pid in held_set else "dev") for pid in unique}


def build_asap_manifest(
    asap_dir: Path | str,
    held_out_ratio: float = 0.3,
    seed: int = 42,
    require_audio: bool = False,
    max_entries: int | None = None,
) -> dict:
    """Build a composition-disjoint dev/held_out manifest from a local ASAP dataset directory."""
    root = Path(asap_dir).resolve()
    meta_path = root / "metadata.csv"
    if not meta_path.is_file():
        raise ValueError(f"ASAP metadata.csv not found in {root}")
    ann_path = root / "asap_annotations.json"
    annotations = json.loads(ann_path.read_text(encoding="utf-8")) if ann_path.is_file() else {}

    with meta_path.open(newline="", encoding="utf-8-sig") as stream:
        rows = list(csv.DictReader(stream))
    if not rows:
        raise ValueError("ASAP metadata.csv has no rows")

    filtered = []
    for row in rows:
        midi_rel = (row.get("midi_performance") or "").strip()
        audio_rel = (row.get("audio_performance") or "").strip()
        xml_rel = (row.get("xml_score") or "").strip()
        if require_audio and (not audio_rel or not (root / audio_rel).is_file()):
            continue
        if not midi_rel or not (root / midi_rel).is_file():
            continue
        filtered.append((row, midi_rel, audio_rel, xml_rel))
    if max_entries is not None:
        filtered = filtered[:max_entries]

    piece_ids = [f"{r.get('composer', '').strip()}::{r.get('title', '').strip()}" for r, *_ in filtered]
    splits = _assign_piece_splits(piece_ids, held_out_ratio=held_out_ratio, seed=seed)

    entries = []
    for idx, (row, midi_rel, audio_rel, xml_rel) in enumerate(filtered, 1):
        piece_id = f"{row.get('composer', '').strip()}::{row.get('title', '').strip()}"
        ann = annotations.get(midi_rel, {})
        ts_dict = ann.get("perf_time_signatures") or {}
        first_meter = None
        if ts_dict:
            first_ts = next(iter(ts_dict.values()))
            if isinstance(first_ts, list) and first_ts:
                first_meter = str(first_ts[0])
        ann_rel = (row.get("performance_annotations") or row.get("performance_anotations") or "").strip()
        entry = {
            "id": f"asap-{idx:04d}-{Path(midi_rel).stem}",
            "piece_id": piece_id,
            "split": splits[piece_id],
            "layout": "piano",
            "performance_truth": str(root / midi_rel),
            "audio": str(root / audio_rel) if audio_rel and (root / audio_rel).is_file() else None,
            "score_truth": str(root / xml_rel) if xml_rel and (root / xml_rel).is_file() else None,
            "beats_truth": str(root / ann_rel) if ann_rel and (root / ann_rel).is_file() else None,
            "meter_truth": first_meter,
        }
        entries.append(entry)
    return validate_manifest({"dataset": "ASAP", "root": str(root), "entries": entries})


def build_maestro_manifest(maestro_dir: Path | str, max_per_split: int | None = None) -> dict:
    """Build a dev/held_out manifest from local MAESTRO CSV (validation -> dev, test -> held_out)."""
    root = Path(maestro_dir).resolve()
    csv_files = sorted(root.glob("maestro-*.csv"))
    if not csv_files:
        raise ValueError(f"No maestro-*.csv metadata file found in {root}")
    with csv_files[-1].open(newline="", encoding="utf-8-sig") as stream:
        rows = list(csv.DictReader(stream))
    counts = {"dev": 0, "held_out": 0}
    entries = []
    for idx, row in enumerate(rows, 1):
        raw_split = (row.get("split") or "").strip().lower()
        if raw_split == "validation":
            split = "dev"
        elif raw_split == "test":
            split = "held_out"
        else:
            continue
        if max_per_split is not None and counts[split] >= max_per_split:
            continue
        audio_rel = (row.get("audio_filename") or "").strip()
        midi_rel = (row.get("midi_filename") or "").strip()
        if not midi_rel or not (root / midi_rel).is_file():
            continue
        counts[split] += 1
        piece_id = f"{row.get('canonical_composer', '').strip()}::{row.get('canonical_title', '').strip()}"
        entries.append({
            "id": f"maestro-{idx:04d}-{Path(midi_rel).stem}",
            "piece_id": piece_id,
            "split": split,
            "layout": "piano",
            "audio": str(root / audio_rel) if audio_rel and (root / audio_rel).is_file() else None,
            "performance_truth": str(root / midi_rel),
            "score_truth": None,
            "beats_truth": None,
        })
    return validate_manifest({"dataset": "MAESTRO", "root": str(root), "entries": entries})


def build_slakh_manifest(slakh_dir: Path | str, max_per_split: int | None = None) -> dict:
    """Build a dev/held_out manifest from local Slakh2100 directory (validation -> dev, test -> held_out)."""
    root = Path(slakh_dir).resolve()
    entries = []
    for folder_name, split in (("validation", "dev"), ("test", "held_out")):
        split_dir = root / folder_name
        if not split_dir.is_dir():
            continue
        added = 0
        for track_dir in sorted(p for p in split_dir.iterdir() if p.is_dir()):
            if max_per_split is not None and added >= max_per_split:
                break
            mix = next((track_dir / name for name in ("mix.flac", "mix.wav") if (track_dir / name).is_file()), None)
            midi = track_dir / "all_src.mid"
            if not midi.is_file():
                continue
            added += 1
            entries.append({
                "id": f"slakh-{folder_name}-{track_dir.name}",
                "piece_id": f"slakh::{track_dir.name}",
                "split": split,
                "layout": "parts",
                "audio": str(mix) if mix else None,
                "performance_truth": str(midi),
                "score_truth": None,
                "beats_truth": None,
            })
    return validate_manifest({"dataset": "Slakh2100", "root": str(root), "entries": entries})


def read_reference_beats(path: Path | str) -> tuple[list[float], list[float], str | None]:
    """Read reference beats and downbeats from Scoreflow beats CSV or ASAP TSV annotation file."""
    path = Path(path)
    text = path.read_text(encoding="utf-8-sig").strip()
    if not text:
        return [], [], None
    lines = [line for line in text.splitlines() if line.strip()]
    first_line = lines[0]
    # CSV format: time_s[,downbeat]
    if "time_s" in first_line and "," in first_line:
        beats, downbeats = [], []
        for row in csv.DictReader(lines):
            t = float(row["time_s"])
            beats.append(t)
            if int(row.get("downbeat") or 0) == 1:
                downbeats.append(t)
        return sorted(beats), sorted(downbeats), None

    # ASAP TSV format: start_s \t end_s \t label (e.g. "db,4/4,0" or "b" or "bR")
    beats, downbeats, meter = [], [], None
    for line in lines:
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        try:
            t = float(parts[0])
        except ValueError:
            continue
        tokens = [tok.strip() for tok in parts[2].split(",") if tok.strip()]
        if not tokens:
            continue
        kind = tokens[0]
        if kind in ("b", "db", "bR"):
            beats.append(t)
        if kind == "db":
            downbeats.append(t)
        for tok in tokens[1:]:
            if "/" in tok and meter is None:
                meter = tok
    return sorted(beats), sorted(downbeats), meter


def evaluate_performance_detailed(
    pred_path: Path | str,
    truth_path: Path | str,
    onset_tolerance: float = 0.05,
    pitch_tolerance_cents: float = 50.0,
) -> dict:
    """Compute onset/pitch/offset F1, missing notes, phantom notes, octave errors and duplicates."""
    pred_path, truth_path = Path(pred_path), Path(truth_path)
    refs = load_events(truth_path)
    preds = load_events(pred_path)
    if not refs:
        raise ValueError(f"No pitched truth notes in {truth_path.name}")

    ref_int = np.array([[r["time_s"], r["end_s"] or (r["time_s"] + 1.0)] for r in refs], dtype=np.float64)
    ref_hz = 440.0 * (2.0 ** ((np.array([r["pitch"] for r in refs], dtype=np.float64) - 69.0) / 12.0))
    has_ends = not any(r["end_s"] is None for r in refs + preds)

    if not preds:
        return {
            "truth_notes": len(refs),
            "predicted_notes": 0,
            "matched_notes": 0,
            "missing_notes": len(refs),
            "phantom_notes": 0,
            "octave_errors": 0,
            "octave_error_rate": 0.0,
            "duplicates": 0,
            "onset_pitch": {"precision": 0.0, "recall": 0.0, "f1": 0.0},
            "onset_pitch_offset": {"precision": 0.0, "recall": 0.0, "f1": 0.0} if has_ends else None,
        }

    est_int = np.array([[p["time_s"], p["end_s"] or (p["time_s"] + 1.0)] for p in preds], dtype=np.float64)
    est_hz = 440.0 * (2.0 ** ((np.array([p["pitch"] for p in preds], dtype=np.float64) - 69.0) / 12.0))

    p_on, r_on, f1_on, _ = mir_eval.transcription.precision_recall_f1_overlap(
        ref_int, ref_hz, est_int, est_hz,
        onset_tolerance=onset_tolerance, pitch_tolerance=pitch_tolerance_cents, offset_ratio=None,
    )
    matched_pairs = mir_eval.transcription.match_notes(
        ref_int, ref_hz, est_int, est_hz,
        onset_tolerance=onset_tolerance, pitch_tolerance=pitch_tolerance_cents, offset_ratio=None,
    )
    matched_ref = {i for i, _ in matched_pairs}
    matched_est = {j for _, j in matched_pairs}
    unmatched_ref = [i for i in range(len(refs)) if i not in matched_ref]
    unmatched_est = [j for j in range(len(preds)) if j not in matched_est]

    # Count one-to-one octave errors among unmatched notes (±12 or ±24 semitones within ±onset_tolerance).
    octave_errors = 0
    used_ref_oct = set()
    for j in unmatched_est:
        pt, pp = preds[j]["time_s"], preds[j]["pitch"]
        best_i, best_dt = None, onset_tolerance + 1.0
        for i in unmatched_ref:
            if i in used_ref_oct:
                continue
            dt = abs(refs[i]["time_s"] - pt)
            dp = abs(refs[i]["pitch"] - pp)
            if dt <= onset_tolerance and (abs(dp - 12.0) <= 0.5 or abs(dp - 24.0) <= 0.5) and dt < best_dt:
                best_i, best_dt = i, dt
        if best_i is not None:
            used_ref_oct.add(best_i)
            octave_errors += 1

    offset_scores = None
    if has_ends:
        p_off, r_off, f1_off, _ = mir_eval.transcription.precision_recall_f1_overlap(
            ref_int, ref_hz, est_int, est_hz,
            onset_tolerance=onset_tolerance, pitch_tolerance=pitch_tolerance_cents,
            offset_ratio=0.2, offset_min_tolerance=0.05,
        )
        offset_scores = {"precision": float(p_off), "recall": float(r_off), "f1": float(f1_off)}

    duplicates = 0
    if pred_path.suffix.lower() == ".json":
        raw = json.loads(pred_path.read_text(encoding="utf-8"))
        if isinstance(raw.get("notes"), list):
            duplicates = count_duplicates(raw["notes"])

    return {
        "truth_notes": len(refs),
        "predicted_notes": len(preds),
        "matched_notes": len(matched_pairs),
        "missing_notes": len(refs) - len(matched_pairs),
        "phantom_notes": len(preds) - len(matched_pairs),
        "octave_errors": octave_errors,
        "octave_error_rate": round(octave_errors / max(len(refs), 1), 5),
        "duplicates": duplicates,
        "onset_pitch": {"precision": float(p_on), "recall": float(r_on), "f1": float(f1_on)},
        "onset_pitch_offset": offset_scores,
    }


def evaluate_rhythm_detailed(
    pred_beats: list[float],
    pred_downbeats: list[float],
    pred_qpm: float,
    pred_meter: str,
    ref_beats: list[float] | None = None,
    ref_downbeats: list[float] | None = None,
    ref_qpm: float | None = None,
    ref_meter: str | None = None,
) -> dict:
    """Measure beat F1, downbeat F1, exact/octave tempo accuracy, and meter accuracy."""
    out: dict[str, object] = {
        "pred_qpm": round(float(pred_qpm), 3),
        "pred_meter": pred_meter,
    }
    if ref_beats and len(ref_beats) >= 2 and len(pred_beats) >= 2:
        out["beat_f1"] = round(float(mir_eval.beat.f_measure(
            np.asarray(ref_beats, dtype=np.float64),
            np.asarray(pred_beats, dtype=np.float64),
            f_measure_threshold=0.07,
        )), 4)
        if ref_qpm is None:
            ibis = np.diff(np.asarray(ref_beats, dtype=np.float64))
            ibis = ibis[ibis > 0.05]
            if len(ibis):
                ref_qpm = float(60.0 / np.median(ibis))
    if ref_downbeats and len(ref_downbeats) >= 2 and len(pred_downbeats) >= 2:
        out["downbeat_f1"] = round(float(mir_eval.beat.f_measure(
            np.asarray(ref_downbeats, dtype=np.float64),
            np.asarray(pred_downbeats, dtype=np.float64),
            f_measure_threshold=0.08,
        )), 4)
    if ref_qpm is not None and ref_qpm > 0:
        err_pct = abs(pred_qpm - ref_qpm) / ref_qpm
        oct_match = any(abs(pred_qpm - ref_qpm * m) / (ref_qpm * m) <= 0.04 for m in (0.5, 1.0, 2.0))
        out["ref_qpm"] = round(float(ref_qpm), 3)
        out["tempo_error_pct"] = round(float(err_pct * 100.0), 3)
        out["tempo_exact_match"] = bool(err_pct <= 0.04)
        out["tempo_octave_match"] = bool(oct_match)
    if ref_meter:
        out["ref_meter"] = ref_meter
        out["meter_match"] = bool(pred_meter == ref_meter)
    return out


def _performance_notes_from_any(path: Path) -> tuple[list[dict], dict | None, dict]:
    """Load performance notes, optional embedded audio_rhythm, and timing/memory metadata."""
    if path.suffix.lower() == ".json":
        raw = json.loads(path.read_text(encoding="utf-8"))
        notes, embedded = load_performance(path)
        meta = {k: raw.get(k) for k in ("engine", "inference_s", "load_s", "peak_process_bytes", "peak_cuda_bytes") if k in raw}
        return notes, embedded, meta
    events = load_events(path)
    notes = [
        dict(id=i, track=0, part=e.get("part") or "Piano", is_drum=False,
             start_s=float(e["time_s"]), end_s=float(e["end_s"] or (e["time_s"] + 0.5)),
             pitch=float(e["pitch"]), velocity=80)
        for i, e in enumerate(events)
    ]
    return notes, None, {}


def evaluate_entry(entry: dict, beat_tracker: str = "auto", quantizer: str = "context") -> dict:
    """Evaluate a single manifest item end-to-end (audio rhythm, performance MIDI, written score)."""
    t0 = time.perf_counter()
    audio_path = Path(entry["audio"]) if entry.get("audio") else None
    perf_truth = Path(entry["performance_truth"]) if entry.get("performance_truth") else None
    perf_pred = Path(entry["performance_pred"]) if entry.get("performance_pred") else None
    score_truth = Path(entry["score_truth"]) if entry.get("score_truth") else None
    score_pred = Path(entry["score_pred"]) if entry.get("score_pred") else None
    beats_truth_path = Path(entry["beats_truth"]) if entry.get("beats_truth") else None

    audio_dur = float(sf.info(audio_path).duration) if audio_path and audio_path.is_file() else None
    rhythm_s = 0.0
    scoring_s = 0.0
    audio_rhythm = None
    if audio_path and audio_path.is_file() and beat_tracker != "midi":
        rs0 = time.perf_counter()
        audio_rhythm = analyze_audio(
            audio_path,
            start_s=float(entry.get("start_s") or 0.0),
            end_s=entry.get("end_s"),
            backend="dsp" if beat_tracker == "auto" else beat_tracker,
        )
        rhythm_s = time.perf_counter() - rs0

    perf_metrics = None
    if perf_pred and perf_truth:
        perf_metrics = evaluate_performance_detailed(perf_pred, perf_truth)

    # Determine notes source for scoring (prediction if supplied, else reference performance for notation-only eval).
    score_metrics = None
    rhythm_out = None
    pred_beats, pred_downbeats, pred_qpm, pred_meter = [], [], None, None
    notes_source = perf_pred or perf_truth
    perf_meta = {}
    if score_pred is None and notes_source and (score_truth or beats_truth_path or entry.get("meter_truth") or entry.get("qpm_truth")):
        notes, embedded_ar, perf_meta = _performance_notes_from_any(notes_source)
        use_ar = audio_rhythm if audio_rhythm is not None else (embedded_ar if beat_tracker != "midi" else None)
        ss0 = time.perf_counter()
        args = SimpleNamespace(
            qpm=None, phase_s=None, meter=None, key=None, pickup_q=None,
            tempo="auto", beats=None, layout=entry.get("layout") or "piano",
            grid="auto", quantizer=quantizer, reduce=False,
        )
        parts, lengths, rhythm_out = quantize(notes, args, audio_rhythm=use_ar)
        pred_qpm = rhythm_out["qpm"]
        pred_meter = rhythm_out["meter"]
        pred_beats = list(rhythm_out["beat_times"])
        bar_q = {"2/4": 2, "4/4": 4}.get(pred_meter, 3)
        # Reconstruct downbeat times from phase_s + beat grid.
        if len(pred_beats) >= 2:
            if rhythm_out["tempo_followed"]:
                zero_idx = -int(rhythm_out["first_beat"])
                pred_downbeats = [pred_beats[i] for i in range(max(0, zero_idx % bar_q), len(pred_beats), bar_q)]
            else:
                dur_end = max(n["end_s"] for n in notes)
                bar_s = bar_q * 60.0 / pred_qpm
                t_db = float(rhythm_out["phase_s"])
                while t_db <= dur_end + 0.05:
                    pred_downbeats.append(t_db)
                    t_db += bar_s
                t_b = float(rhythm_out["phase_s"])
                step_s = 60.0 / pred_qpm
                pred_beats = []
                while t_b <= dur_end + 0.05:
                    pred_beats.append(t_b)
                    t_b += step_s
        if score_truth:
            with tempfile.TemporaryDirectory() as tmp:
                xml = write_score(Path(tmp), entry["id"], parts, lengths, rhythm_out, args.layout == "piano")
                score_metrics = compare_scores(score_truth, xml)
        scoring_s = time.perf_counter() - ss0
    elif score_pred and score_truth:
        score_metrics = compare_scores(score_truth, score_pred)

    if pred_qpm is None and audio_rhythm is not None:
        pred_qpm = audio_rhythm["qpm"]
        pred_meter = audio_rhythm["meter"]
        pred_beats = audio_rhythm["beat_times"]
        pred_downbeats = audio_rhythm["downbeat_times"]

    rhythm_metrics = None
    ref_beats, ref_downbeats, ann_meter = ([], [], None)
    if beats_truth_path and beats_truth_path.is_file():
        ref_beats, ref_downbeats, ann_meter = read_reference_beats(beats_truth_path)
    ref_meter = entry.get("meter_truth") or ann_meter
    ref_qpm = entry.get("qpm_truth")
    if pred_qpm is not None and (ref_beats or ref_downbeats or ref_meter or ref_qpm):
        rhythm_metrics = evaluate_rhythm_detailed(
            pred_beats, pred_downbeats, pred_qpm, pred_meter or "4/4",
            ref_beats=ref_beats or None, ref_downbeats=ref_downbeats or None,
            ref_qpm=float(ref_qpm) if ref_qpm is not None else None, ref_meter=ref_meter,
        )

    total_s = time.perf_counter() - t0
    return {
        "id": entry["id"],
        "piece_id": entry.get("piece_id") or entry["id"],
        "split": entry["split"],
        "performance": perf_metrics,
        "rhythm": rhythm_metrics,
        "score": score_metrics,
        "confidence": (rhythm_out or {}).get("confidence") or (audio_rhythm or {}).get("confidence"),
        "rhythm_source": (rhythm_out or {}).get("rhythm_source") or (audio_rhythm or {}).get("source"),
        "efficiency": {
            "audio_duration_s": round(audio_dur, 4) if audio_dur is not None else None,
            "rhythm_s": round(rhythm_s, 4),
            "scoring_s": round(scoring_s, 4),
            "total_s": round(total_s, 4),
            "realtime_factor": round(total_s / audio_dur, 4) if audio_dur and audio_dur > 0 else None,
            "inference_s": perf_meta.get("inference_s"),
            "peak_process_bytes": perf_meta.get("peak_process_bytes") or peak_memory(),
            "peak_cuda_bytes": perf_meta.get("peak_cuda_bytes"),
        },
    }


def _mean_or_none(values: list[float]) -> float | None:
    return round(float(np.mean(values)), 4) if values else None


def aggregate_results(items: list[dict]) -> dict:
    """Aggregate per-item metrics into macro means and micro totals."""
    perf_items = [it["performance"] for it in items if it.get("performance")]
    rhythm_items = [it["rhythm"] for it in items if it.get("rhythm")]
    score_items = [it["score"] for it in items if it.get("score")]
    eff_items = [it["efficiency"] for it in items if it.get("efficiency")]

    summary: dict[str, object] = {"count": len(items)}
    if perf_items:
        total_truth = sum(p["truth_notes"] for p in perf_items)
        total_pred = sum(p["predicted_notes"] for p in perf_items)
        total_matched = sum(p["matched_notes"] for p in perf_items)
        total_oct = sum(p["octave_errors"] for p in perf_items)
        off_f1s = [p["onset_pitch_offset"]["f1"] for p in perf_items if p.get("onset_pitch_offset")]
        summary["performance"] = {
            "count": len(perf_items),
            "truth_notes": total_truth,
            "predicted_notes": total_pred,
            "missing_notes": sum(p["missing_notes"] for p in perf_items),
            "phantom_notes": sum(p["phantom_notes"] for p in perf_items),
            "octave_errors": total_oct,
            "octave_error_rate": round(total_oct / max(total_truth, 1), 5),
            "duplicates": sum(p["duplicates"] for p in perf_items),
            "macro_onset_precision": _mean_or_none([p["onset_pitch"]["precision"] for p in perf_items]),
            "macro_onset_recall": _mean_or_none([p["onset_pitch"]["recall"] for p in perf_items]),
            "macro_onset_f1": _mean_or_none([p["onset_pitch"]["f1"] for p in perf_items]),
            "micro_onset_f1": round(2.0 * total_matched / max(total_truth + total_pred, 1), 4),
            "macro_offset_f1": _mean_or_none(off_f1s),
        }
    if rhythm_items:
        summary["rhythm"] = {
            "count": len(rhythm_items),
            "beat_f1": _mean_or_none([r["beat_f1"] for r in rhythm_items if "beat_f1" in r]),
            "downbeat_f1": _mean_or_none([r["downbeat_f1"] for r in rhythm_items if "downbeat_f1" in r]),
            "tempo_exact_rate": _mean_or_none([float(r["tempo_exact_match"]) for r in rhythm_items if "tempo_exact_match" in r]),
            "tempo_octave_rate": _mean_or_none([float(r["tempo_octave_match"]) for r in rhythm_items if "tempo_octave_match" in r]),
            "meter_accuracy": _mean_or_none([float(r["meter_match"]) for r in rhythm_items if "meter_match" in r]),
        }
    if score_items:
        summary["score"] = {
            "count": len(score_items),
            "attacks_f1": _mean_or_none([s["attacks"]["f1"] for s in score_items]),
            "duration_accuracy": _mean_or_none([s["lengths"] for s in score_items]),
            "bar_position_accuracy": _mean_or_none([s["bar_position"] for s in score_items]),
            "staff_accuracy": _mean_or_none([s["staff"] for s in score_items]),
            "spelling_accuracy": _mean_or_none([s["spelling"] for s in score_items]),
            "edits_per_100": _mean_or_none([s["edits_per_100"] for s in score_items]),
            "strict_attacks_f1": _mean_or_none([s["strict"]["attacks"]["f1"] for s in score_items]),
            "strict_durations_f1": _mean_or_none([s["strict"]["durations"]["f1"] for s in score_items]),
            "strict_written_f1": _mean_or_none([s["strict"]["written"]["f1"] for s in score_items]),
        }
    if eff_items:
        rtfs = [e["realtime_factor"] for e in eff_items if e.get("realtime_factor") is not None]
        peaks = [e["peak_process_bytes"] for e in eff_items if e.get("peak_process_bytes")]
        summary["efficiency"] = {
            "total_runtime_s": round(sum(e["total_s"] for e in eff_items), 4),
            "mean_realtime_factor": _mean_or_none(rtfs),
            "max_peak_process_bytes": max(peaks) if peaks else None,
        }
    return summary


def paired_bootstrap_ci(
    baseline_vals: list[float],
    candidate_vals: list[float],
    n_resamples: int = 1000,
    seed: int = 42,
) -> dict:
    """Paired 95% bootstrap confidence interval for ``candidate - baseline`` across recordings."""
    if len(baseline_vals) != len(candidate_vals) or not baseline_vals:
        raise ValueError("Paired bootstrap requires equal-length non-empty value lists")
    diffs = np.asarray(candidate_vals, dtype=np.float64) - np.asarray(baseline_vals, dtype=np.float64)
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(diffs), size=(n_resamples, len(diffs)))
    means = diffs[idx].mean(axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return {
        "mean_delta": round(float(diffs.mean()), 5),
        "ci95_low": round(float(lo), 5),
        "ci95_high": round(float(hi), 5),
        "n_pairs": len(diffs),
    }


def _fmt_pct(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.2%}"


def _fmt_num(value: float | None, digits: int = 2) -> str:
    return "N/A" if value is None else f"{value:.{digits}f}"


def write_suite_report(result: dict, output: Path | str) -> Path:
    """Write ``suite-report.json`` and ``suite-report.md`` into a fresh outputs/eval-suite-* folder."""
    folder = compare.new_folder(Path(output), "eval-suite-")
    (folder / "suite-report.json").write_text(
        json.dumps(result, indent=2, allow_nan=False), encoding="utf-8"
    )
    lines = [
        f"# Evaluation suite report: {result.get('dataset') or 'custom'}",
        "",
        f"Manifest: `{result['manifest']}` | Beat tracker: `{result['beat_tracker']}` | Quantizer: `{result['quantizer']}`",
        "",
    ]
    for split_name in ("dev", "held_out"):
        agg = result["splits"].get(split_name)
        if not agg or not agg.get("count"):
            continue
        lines.append(f"## Split: `{split_name}` ({agg['count']} recordings)")
        lines.append("")
        if perf := agg.get("performance"):
            lines += [
                "### Performance transcription",
                "",
                "| Metric | Value |", "|---|---:|",
                f"| Onset + pitch Precision / Recall / F1 (macro) | {_fmt_pct(perf['macro_onset_precision'])} / {_fmt_pct(perf['macro_onset_recall'])} / {_fmt_pct(perf['macro_onset_f1'])} |",
                f"| Onset + pitch F1 (micro) | {_fmt_pct(perf['micro_onset_f1'])} |",
                f"| Onset + pitch + offset F1 (macro) | {_fmt_pct(perf['macro_offset_f1'])} |",
                f"| Missing / phantom notes | {perf['missing_notes']} / {perf['phantom_notes']} (of {perf['truth_notes']} truth) |",
                f"| Octave errors | {perf['octave_errors']} ({_fmt_pct(perf['octave_error_rate'])}) |",
                f"| Cross-track duplicates | {perf['duplicates']} |",
                "",
            ]
        if rhy := agg.get("rhythm"):
            lines += [
                "### Rhythm, tempo and meter",
                "",
                "| Metric | Value |", "|---|---:|",
                f"| Beat F1 (±70 ms) | {_fmt_pct(rhy['beat_f1'])} |",
                f"| Downbeat F1 (±80 ms) | {_fmt_pct(rhy['downbeat_f1'])} |",
                f"| Tempo accuracy (exact / octave) | {_fmt_pct(rhy['tempo_exact_rate'])} / {_fmt_pct(rhy['tempo_octave_rate'])} |",
                f"| Meter accuracy | {_fmt_pct(rhy['meter_accuracy'])} |",
                "",
            ]
        if sc := agg.get("score"):
            lines += [
                "### Written sheet music",
                "",
                "| Metric | Value |", "|---|---:|",
                f"| Rhythm attacks F1 (normalized) | {_fmt_pct(sc['attacks_f1'])} |",
                f"| Duration accuracy | {_fmt_pct(sc['duration_accuracy'])} |",
                f"| Bar position accuracy | {_fmt_pct(sc['bar_position_accuracy'])} |",
                f"| Staff assignment accuracy | {_fmt_pct(sc['staff_accuracy'])} |",
                f"| Enharmonic spelling accuracy | {_fmt_pct(sc['spelling_accuracy'])} |",
                f"| Estimated edits per 100 notes | {_fmt_num(sc['edits_per_100'], 1)} |",
                f"| Strict F1 (attacks / +durations / +written) | {_fmt_pct(sc['strict_attacks_f1'])} / {_fmt_pct(sc['strict_durations_f1'])} / {_fmt_pct(sc['strict_written_f1'])} |",
                "",
            ]
        if eff := agg.get("efficiency"):
            mem_mb = f"{eff['max_peak_process_bytes'] / (1024 * 1024):.1f} MB" if eff.get("max_peak_process_bytes") else "N/A"
            lines += [
                "### Speed and memory",
                "",
                f"- Total runtime: {eff['total_runtime_s']:.2f} s | Mean real-time factor: {_fmt_num(eff['mean_realtime_factor'], 3)} | Peak RSS: {mem_mb}",
                "",
            ]

    report = folder / "suite-report.md"
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report


def run_eval_suite(
    manifest_path: Path | str,
    output: Path | str = Path("outputs"),
    split: str = "all",
    beat_tracker: str = "auto",
    quantizer: str = "context",
) -> Path:
    """Run the evaluation suite over a validated manifest and write Markdown + JSON reports."""
    manifest = load_manifest(manifest_path)
    selected = [
        entry for entry in manifest["entries"]
        if split == "all" or entry["split"] == split
    ]
    if not selected:
        raise ValueError(f"No manifest entries matched split={split!r}")
    items = [evaluate_entry(entry, beat_tracker=beat_tracker, quantizer=quantizer) for entry in selected]
    splits_summary = {
        s: aggregate_results([it for it in items if it["split"] == s])
        for s in ("dev", "held_out")
    }
    result = {
        "dataset": manifest.get("dataset"),
        "manifest": Path(manifest_path).name,
        "beat_tracker": beat_tracker,
        "quantizer": quantizer,
        "splits": splits_summary,
        "items": items,
    }
    return write_suite_report(result, output)
