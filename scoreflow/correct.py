"""Polyphonic audio-vs-score verification and iterative automatic correction workflow.

Replaces monophonic-only comparison when verifying polyphonic scores (e.g. piano)
by comparing the original recording against a synthesized render of the generated
MusicXML score using an 84-bin semitone log-spectrogram and 12-bin chroma similarity.

Workflow:
1. Score the baseline performance to MusicXML and synthesize a polyphonic audio render.
2. Compare the render against the original recording to detect unsupported phantom notes,
   octave mismatches, and missing residual spectral energy.
3. Generate conservative correction candidates (prune phantoms, shift octaves, recover
   strong missing fundamentals) and re-score / re-render each candidate.
4. Retain a candidate only when it strictly improves the independent polyphonic
   verification score against the original recording.
5. Store every iteration in an immutable ``revision-NNN/`` folder with ``history.json``
   and ``correction-report.md``, supporting non-destructive ``rollback_revision``.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from scipy import signal
import soundfile

import compare as _compare
from .score import load_performance, score_performance

ANALYSIS_SR = 22050
MIDI_MIN = 24  # C1 (32.7 Hz)
MIDI_MAX = 107  # B7 (3951 Hz)
N_BINS = MIDI_MAX - MIDI_MIN + 1  # 84 semitones
HOP_SAMPLES = 441  # 20 ms at 22050 Hz
N_FFT = 4096  # ~186 ms window (~5.38 Hz bin spacing)


def _to_mono_22k(samples: np.ndarray, sr: int) -> np.ndarray:
    mono = np.asarray(samples, dtype=np.float64)
    if mono.ndim > 1:
        mono = mono.mean(axis=1)
    if sr != ANALYSIS_SR:
        g = int(np.gcd(sr, ANALYSIS_SR))
        mono = signal.resample_poly(mono, ANALYSIS_SR // g, sr // g)
    peak = float(np.max(np.abs(mono))) if mono.size else 0.0
    if peak > 1e-9:
        mono = mono / peak
    return mono


def _semitone_filterbank(sr: int = ANALYSIS_SR, n_fft: int = N_FFT) -> np.ndarray:
    """Build an (84, n_fft//2 + 1) triangular semitone filterbank for MIDI 24..107."""
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
    fb = np.zeros((N_BINS, len(freqs)), dtype=np.float64)
    for idx in range(N_BINS):
        midi = MIDI_MIN + idx
        f_center = 440.0 * (2.0 ** ((midi - 69) / 12.0))
        f_lo = 440.0 * (2.0 ** ((midi - 69 - 0.5) / 12.0))
        f_hi = 440.0 * (2.0 ** ((midi - 69 + 0.5) / 12.0))
        # Ensure at least the nearest FFT bin is captured at low frequencies.
        rising = (freqs >= f_lo) & (freqs <= f_center)
        falling = (freqs > f_center) & (freqs <= f_hi)
        if np.any(rising):
            fb[idx, rising] = (freqs[rising] - f_lo) / max(f_center - f_lo, 1e-6)
        if np.any(falling):
            fb[idx, falling] = (f_hi - freqs[falling]) / max(f_hi - f_center, 1e-6)
        if fb[idx].sum() <= 1e-9:
            nearest = int(np.argmin(np.abs(freqs - f_center)))
            fb[idx, nearest] = 1.0
        else:
            fb[idx] /= fb[idx].sum()
    return fb


_FILTERBANK_CACHE: np.ndarray | None = None


def _get_filterbank() -> np.ndarray:
    global _FILTERBANK_CACHE
    if _FILTERBANK_CACHE is None:
        _FILTERBANK_CACHE = _semitone_filterbank()
    return _FILTERBANK_CACHE


def compute_semitone_spectrogram(samples: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray]:
    """Compute an (84, T) normalized log-magnitude semitone spectrogram and frame times."""
    mono = _to_mono_22k(samples, sr)
    if mono.size < N_FFT:
        mono = np.pad(mono, (0, N_FFT - mono.size))
    _, times, zxx = signal.stft(
        mono,
        fs=ANALYSIS_SR,
        window="hann",
        nperseg=N_FFT,
        noverlap=N_FFT - HOP_SAMPLES,
        boundary="zeros",
        padded=True,
    )
    mag = np.abs(zxx)
    fb = _get_filterbank()
    semi = fb @ mag  # (84, T)
    log_semi = np.log1p(20.0 * semi)
    return log_semi, times


def _spectrogram_to_chroma(semi: np.ndarray) -> np.ndarray:
    """Fold an (84, T) semitone spectrogram (starting at C1, pc=0) into (12, T) chroma."""
    chroma = np.zeros((12, semi.shape[1]), dtype=np.float64)
    for pc in range(12):
        chroma[pc] = semi[pc::12].sum(axis=0)
    return chroma


def _frame_cosine(a: np.ndarray, b: np.ndarray) -> float:
    n = min(a.shape[1], b.shape[1])
    if n == 0:
        return 0.0
    a_c = a[:, :n]
    b_c = b[:, :n]
    na = np.linalg.norm(a_c, axis=0)
    nb = np.linalg.norm(b_c, axis=0)
    active = (na > 1e-4) | (nb > 1e-4)
    if not np.any(active):
        return 1.0
    dots = np.sum(a_c[:, active] * b_c[:, active], axis=0)
    denom = np.maximum(na[active] * nb[active], 1e-9)
    return float(np.mean(dots / denom))


def render_musicxml_to_audio(xml_path: Path, sample_rate: int = ANALYSIS_SR) -> tuple[np.ndarray, int, list[dict]]:
    """Synthesize a MusicXML score headlessly via compare.py into a polyphonic mono array."""
    rendered = _compare.render_score(xml_path)
    all_notes = [n for part in rendered["parts"] for n in part["notes"]]
    end_s = float(rendered["end_s"])
    if not all_notes:
        return np.zeros(sample_rate, dtype=np.float64), sample_rate, []
    audio = _compare.synthesize(all_notes, end_s, rate=sample_rate)
    return np.asarray(audio, dtype=np.float64), sample_rate, all_notes


def compare_polyphonic_audio(
    orig_samples: np.ndarray,
    orig_sr: int,
    render_samples: np.ndarray,
    render_sr: int,
    notes: list[dict],
) -> dict:
    """Compare original audio against a rendered score with polyphonic spectral evidence.

    Returns metrics (``overall_score``, ``semitone_cosine``, ``chroma_cosine``,
    ``mean_note_support``) and actionable ``discrepancies`` (``unsupported_phantom``,
    ``octave_mismatch``, ``missing_energy``).
    """
    orig_spec, times = compute_semitone_spectrogram(orig_samples, orig_sr)
    rend_spec, _ = compute_semitone_spectrogram(render_samples, render_sr)

    n_frames = min(orig_spec.shape[1], rend_spec.shape[1])
    orig_spec = orig_spec[:, :n_frames]
    rend_spec = rend_spec[:, :n_frames]
    times = times[:n_frames]
    hop_s = HOP_SAMPLES / ANALYSIS_SR

    semitone_cos = _frame_cosine(orig_spec, rend_spec)
    chroma_cos = _frame_cosine(_spectrogram_to_chroma(orig_spec), _spectrogram_to_chroma(rend_spec))

    # Normalize each spectrogram by its 95th percentile active value for cross-file amplitude invariance.
    orig_scale = float(np.percentile(orig_spec[orig_spec > 1e-4], 95)) if np.any(orig_spec > 1e-4) else 1.0
    rend_scale = float(np.percentile(rend_spec[rend_spec > 1e-4], 95)) if np.any(rend_spec > 1e-4) else 1.0
    orig_n = orig_spec / max(orig_scale, 1e-6)
    rend_n = rend_spec / max(rend_scale, 1e-6)

    def pitch_energy(midi_pitch: int, f0: int, f1: int) -> float:
        idx = midi_pitch - MIDI_MIN
        if not (0 <= idx < N_BINS) or f1 <= f0:
            return 0.0
        # Fundamental carries primary weight; 2nd harmonic (+12) confirms pitched tone.
        e0 = float(np.mean(orig_n[idx, f0:f1]))
        e_oct = float(np.mean(orig_n[idx + 12, f0:f1])) if idx + 12 < N_BINS else e0 * 0.5
        return 0.78 * e0 + 0.22 * e_oct

    def fundamental_only(midi_pitch: int, f0: int, f1: int) -> float:
        idx = midi_pitch - MIDI_MIN
        if not (0 <= idx < N_BINS) or f1 <= f0:
            return 0.0
        return float(np.mean(orig_n[idx, f0:f1]))

    note_supports = []
    phantoms = []
    octave_mismatches = []

    pitched_notes = [n for n in notes if not n.get("is_drum")]
    active_pitch_set = {(round(n["pitch"]), round(n["start_s"] / 0.1)) for n in pitched_notes}

    for n in pitched_notes:
        p = int(round(n["pitch"]))
        f0 = max(0, int(round(n["start_s"] / hop_s)))
        f1 = min(n_frames, max(f0 + 1, int(round(n["end_s"] / hop_s))))
        if f0 >= n_frames:
            continue
        supp = pitch_energy(p, f0, f1)
        f_cur = fundamental_only(p, f0, f1)
        note_supports.append(min(1.0, supp))

        # Check octave mismatch: is p-12 or p+12 strongly present in the recording while p is weak?
        f_dn = fundamental_only(p - 12, f0, f1) if p - 12 >= MIDI_MIN else 0.0
        f_up = fundamental_only(p + 12, f0, f1) if p + 12 <= MIDI_MAX else 0.0
        # Avoid falsely shifting a note if the target octave already has a simultaneous note.
        bucket = round(n["start_s"] / 0.1)
        if f_dn >= 0.42 and f_dn > max(f_cur * 2.0, 0.25) and (p - 12, bucket) not in active_pitch_set:
            octave_mismatches.append({
                "note_id": n.get("id"),
                "pitch": p,
                "suggested_pitch": p - 12,
                "start_s": round(float(n["start_s"]), 4),
                "end_s": round(float(n["end_s"]), 4),
                "current_support": round(f_cur, 4),
                "suggested_support": round(f_dn, 4),
            })
        elif f_up >= 0.42 and f_up > max(f_cur * 2.2, 0.25) and (p + 12, bucket) not in active_pitch_set:
            # Make sure p itself isn't simply a lower note with strong 2nd harmonic!
            if f_cur < 0.18:
                octave_mismatches.append({
                    "note_id": n.get("id"),
                    "pitch": p,
                    "suggested_pitch": p + 12,
                    "start_s": round(float(n["start_s"]), 4),
                    "end_s": round(float(n["end_s"]), 4),
                    "current_support": round(f_cur, 4),
                    "suggested_support": round(f_up, 4),
                })
        elif f_cur < 0.12 and supp < 0.16:
            phantoms.append({
                "note_id": n.get("id"),
                "pitch": p,
                "start_s": round(float(n["start_s"]), 4),
                "end_s": round(float(n["end_s"]), 4),
                "support": round(supp, 4),
                "confidence": round(float(n.get("confidence", 0.5)), 4),
            })

    # Detect sustained residual spectral energy in the original recording missing from the render.
    residual = np.maximum(0.0, orig_n - 0.85 * rend_n)
    missing_energy = []
    min_run = max(4, int(round(0.08 / hop_s)))  # >= 80 ms sustained peak
    # Scan for strong local pitch peaks in residual spectrogram (suppress overtone ghosts).
    for idx in range(N_BINS):
        row = residual[idx]
        # Suppress bins that are just 2nd/3rd harmonics of a stronger active fundamental in orig_n.
        active_mask = row >= 0.45
        if not np.any(active_mask):
            continue
        padded = np.concatenate(([False], active_mask, [False]))
        starts = np.where(padded[1:] & ~padded[:-1])[0]
        ends = np.where(~padded[1:] & padded[:-1])[0]
        for s_f, e_f in zip(starts, ends):
            if e_f - s_f < min_run:
                continue
            mean_e = float(np.mean(row[s_f:e_f]))
            # Skip if a stronger fundamental exists an octave or twelfth below at the same frames.
            if idx >= 12 and float(np.mean(orig_n[idx - 12, s_f:e_f])) >= mean_e * 0.75:
                continue
            if idx >= 19 and float(np.mean(orig_n[idx - 19, s_f:e_f])) >= mean_e * 0.85:
                continue
            # Also skip if adjacent semitone is stronger (spectral leakage).
            if idx > 0 and float(np.mean(row[s_f:e_f])) < float(np.mean(residual[idx - 1, s_f:e_f])):
                continue
            if idx + 1 < N_BINS and float(np.mean(row[s_f:e_f])) < float(np.mean(residual[idx + 1, s_f:e_f])):
                continue
            missing_energy.append({
                "pitch": MIDI_MIN + idx,
                "start_s": round(float(s_f * hop_s), 4),
                "end_s": round(float(e_f * hop_s), 4),
                "residual_energy": round(mean_e, 4),
            })

    mean_support = float(np.mean(note_supports)) if note_supports else 0.0
    overall = float(np.clip(0.45 * semitone_cos + 0.35 * chroma_cos + 0.20 * mean_support, 0.0, 1.0))

    return {
        "overall_score": round(overall, 4),
        "semitone_cosine": round(semitone_cos, 4),
        "chroma_cosine": round(chroma_cos, 4),
        "mean_note_support": round(mean_support, 4),
        "note_count": len(pitched_notes),
        "discrepancies": {
            "unsupported_phantom": phantoms,
            "octave_mismatch": octave_mismatches,
            "missing_energy": missing_energy[:20],
        },
    }


def generate_correction_candidates(notes: list[dict], verification: dict) -> list[dict]:
    """Build discrete, auditable candidate edits from polyphonic verification discrepancies."""
    disc = verification.get("discrepancies", {})
    candidates = []

    # Candidate 1: fix high-confidence octave mismatches.
    octs = disc.get("octave_mismatch", [])
    if octs:
        by_id = {o["note_id"]: o["suggested_pitch"] for o in octs if o.get("note_id") is not None}
        if by_id:
            edited = copy.deepcopy(notes)
            changed = 0
            for n in edited:
                if n.get("id") in by_id:
                    n["pitch"] = int(by_id[n["id"]])
                    changed += 1
            if changed:
                candidates.append({
                    "kind": "fix_octave",
                    "summary": f"Shift {changed} octave-mismatched note(s) to spectrally supported octave",
                    "notes": edited,
                    "changed_ids": sorted(by_id),
                })

    # Candidate 2: prune clearly unsupported phantom notes.
    phantoms = [p for p in disc.get("unsupported_phantom", []) if p.get("note_id") is not None]
    if phantoms:
        drop_ids = {p["note_id"] for p in phantoms}
        edited = [copy.deepcopy(n) for n in notes if n.get("id") not in drop_ids]
        if edited and len(edited) < len(notes):
            candidates.append({
                "kind": "prune_phantom",
                "summary": f"Remove {len(notes) - len(edited)} spectrally unsupported phantom note(s)",
                "notes": edited,
                "removed_ids": sorted(drop_ids),
            })

    # Candidate 3: recover strong missing fundamentals from residual spectrum.
    missing = [m for m in disc.get("missing_energy", []) if m.get("residual_energy", 0.0) >= 0.50]
    if missing:
        edited = copy.deepcopy(notes)
        next_id = max((int(n.get("id", 0)) for n in edited), default=0) + 1
        default_part = edited[0].get("part", "Piano") if edited else "Piano"
        default_track = edited[0].get("track", 0) if edited else 0
        added = []
        for m in missing[:8]:
            # Skip if a note of the same pitch already overlaps this span.
            if any(
                round(n["pitch"]) == m["pitch"]
                and n["start_s"] < m["end_s"]
                and n["end_s"] > m["start_s"]
                for n in edited
            ):
                continue
            new_note = {
                "id": next_id,
                "track": default_track,
                "part": default_part,
                "is_drum": False,
                "pitch": int(m["pitch"]),
                "start_s": float(m["start_s"]),
                "end_s": float(m["end_s"]),
                "velocity": 80,
                "confidence": round(min(0.85, float(m["residual_energy"])), 4),
            }
            edited.append(new_note)
            added.append(next_id)
            next_id += 1
        if added:
            edited.sort(key=lambda n: (n["start_s"], n["pitch"]))
            candidates.append({
                "kind": "recover_missing",
                "summary": f"Recover {len(added)} missing note(s) supported by residual spectrogram",
                "notes": edited,
                "added_ids": added,
            })

    return candidates


def _make_score_args(perf_path: Path, out_dir: Path, score_options: dict | None = None) -> SimpleNamespace:
    opts = dict(score_options or {})
    return SimpleNamespace(
        performance=perf_path,
        output=out_dir,
        title=opts.get("title"),
        qpm=opts.get("qpm"),
        phase_s=opts.get("phase_s"),
        meter=opts.get("meter", "auto"),
        key=opts.get("key", "auto"),
        pickup_q=opts.get("pickup_q"),
        grid=opts.get("grid", "auto"),
        quantizer=opts.get("quantizer", "auto"),
        layout=opts.get("layout", "auto"),
        reduce=bool(opts.get("reduce", False)),
        tempo=opts.get("tempo", "auto"),
        beats=opts.get("beats"),
        audio=opts.get("audio"),
        beat_tracker=opts.get("beat_tracker", "auto"),
        piano_mode=opts.get("piano_mode", "faithful"),
        chords=bool(opts.get("chords", False)),
        pedal=bool(opts.get("pedal", False)),
        engrave="none",
        musescore=None,
        engrave_timeout=60,
    )


def _evaluate_notes_into_revision(
    rev_dir: Path,
    notes: list[dict],
    orig_samples: np.ndarray,
    orig_sr: int,
    score_options: dict | None = None,
) -> dict:
    rev_dir.mkdir(parents=True, exist_ok=True)
    perf_path = rev_dir / "performance.json"
    perf_path.write_text(json.dumps({"notes": notes}, indent=2), encoding="utf-8")
    score_out = rev_dir / "score"
    report_path, _ = score_performance(_make_score_args(perf_path, score_out, score_options))
    score_folder = report_path.parent
    xml_path = score_folder / "score.musicxml"
    rend_audio, rend_sr, rendered_notes = render_musicxml_to_audio(xml_path)
    render_wav = rev_dir / "render.wav"
    soundfile.write(render_wav, rend_audio, rend_sr)
    verification = compare_polyphonic_audio(orig_samples, orig_sr, rend_audio, rend_sr, notes)
    (rev_dir / "verification.json").write_text(json.dumps(verification, indent=2), encoding="utf-8")
    return {
        "revision": rev_dir.name,
        "performance": str(perf_path.relative_to(rev_dir.parent)),
        "score_xml": str(xml_path.relative_to(rev_dir.parent)),
        "render_wav": str(render_wav.relative_to(rev_dir.parent)),
        "rendered_note_count": len(rendered_notes),
        "verification": verification,
    }


def _write_correction_report(out_dir: Path, history: dict) -> Path:
    revs = history["revisions"]
    baseline = revs[0]
    active = next(r for r in revs if r["revision"] == history["active_revision"])
    b_v = baseline["verification"]
    a_v = active["verification"]
    lines = [
        f"# Automatic Correction Report",
        "",
        f"- Source audio: `{history['audio']}`",
        f"- Source performance: `{history['source_performance']}`",
        f"- Active revision: **{history['active_revision']}** (of {len(revs)} saved revisions)",
        "",
        "## Before vs After Polyphonic Verification",
        "",
        "| Metric | Baseline (`revision-000`) | Active (`" + history["active_revision"] + "`) | Delta |",
        "|---|---:|---:|---:|",
        f"| Overall score | {b_v['overall_score']:.4f} | {a_v['overall_score']:.4f} | {a_v['overall_score'] - b_v['overall_score']:+.4f} |",
        f"| Semitone cosine | {b_v['semitone_cosine']:.4f} | {a_v['semitone_cosine']:.4f} | {a_v['semitone_cosine'] - b_v['semitone_cosine']:+.4f} |",
        f"| Chroma cosine | {b_v['chroma_cosine']:.4f} | {a_v['chroma_cosine']:.4f} | {a_v['chroma_cosine'] - b_v['chroma_cosine']:+.4f} |",
        f"| Mean note support | {b_v['mean_note_support']:.4f} | {a_v['mean_note_support']:.4f} | {a_v['mean_note_support'] - b_v['mean_note_support']:+.4f} |",
        f"| Note count | {b_v['note_count']} | {a_v['note_count']} | {a_v['note_count'] - b_v['note_count']:+d} |",
        "",
        "## Revision History",
        "",
    ]
    for r in revs:
        v = r["verification"]
        marker = " *(active)*" if r["revision"] == history["active_revision"] else ""
        lines.append(
            f"- **{r['revision']}**{marker}: score `{v['overall_score']:.4f}` "
            f"(notes: {v['note_count']}) — {r.get('change_summary', 'Baseline')}"
        )
    if history.get("rollbacks"):
        lines.extend(["", "## Rollbacks", ""])
        for rb in history["rollbacks"]:
            lines.append(f"- {rb['timestamp']}: `{rb['from']}` -> `{rb['to']}`")
    report_path = out_dir / "correction-report.md"
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report_path


def refine_score(
    audio_path: Path,
    performance_path: Path,
    output_dir: Path,
    max_iterations: int = 3,
    min_improvement: float = 0.005,
    score_options: dict | None = None,
) -> dict:
    """Run the iterative polyphonic verification and correction workflow.

    Original audio and performance files are strictly read-only. Every accepted
    iteration is stored in its own immutable ``revision-NNN`` directory.
    """
    orig_sr, orig_samples = _compare.read_audio(audio_path)
    notes, _ = load_performance(performance_path)

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Revision 000: baseline.
    baseline_rec = _evaluate_notes_into_revision(
        output_dir / "revision-000", notes, orig_samples, orig_sr, score_options
    )
    baseline_rec["change_summary"] = "Initial baseline transcription"
    baseline_rec["kind"] = "baseline"

    revisions = [baseline_rec]
    rejected_log = []
    current_notes = copy.deepcopy(notes)
    current_ver = baseline_rec["verification"]

    for step_idx in range(1, max_iterations + 1):
        candidates = generate_correction_candidates(current_notes, current_ver)
        if not candidates:
            break

        best_cand = None
        best_eval = None
        best_gain = 0.0
        probe_root = output_dir / f".probe-{step_idx:03d}"

        for c_idx, cand in enumerate(candidates):
            probe_dir = probe_root / f"cand-{c_idx:02d}-{cand['kind']}"
            ev = _evaluate_notes_into_revision(
                probe_dir, cand["notes"], orig_samples, orig_sr, score_options
            )
            gain = ev["verification"]["overall_score"] - current_ver["overall_score"]
            if gain >= min_improvement and gain > best_gain:
                best_gain = gain
                best_cand = cand
                best_eval = ev
            else:
                rejected_log.append({
                    "iteration": step_idx,
                    "kind": cand["kind"],
                    "summary": cand["summary"],
                    "score": ev["verification"]["overall_score"],
                    "delta": round(gain, 4),
                    "reason": "below_min_improvement",
                })

        # Clean up probe scratch directories after choosing.
        if probe_root.exists():
            import shutil
            shutil.rmtree(probe_root, ignore_errors=True)

        if best_cand is None or best_eval is None:
            break

        # Persist winning candidate as an immutable revision folder.
        rev_name = f"revision-{len(revisions):03d}"
        rev_rec = _evaluate_notes_into_revision(
            output_dir / rev_name, best_cand["notes"], orig_samples, orig_sr, score_options
        )
        rev_rec["change_summary"] = best_cand["summary"]
        rev_rec["kind"] = best_cand["kind"]
        rev_rec["score_delta"] = round(
            rev_rec["verification"]["overall_score"] - current_ver["overall_score"], 4
        )
        revisions.append(rev_rec)
        current_notes = best_cand["notes"]
        current_ver = rev_rec["verification"]

    history = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "audio": str(audio_path),
        "source_performance": str(performance_path),
        "active_revision": revisions[-1]["revision"],
        "revisions": revisions,
        "rejected_candidates": rejected_log,
        "rollbacks": [],
    }
    (output_dir / "history.json").write_text(json.dumps(history, indent=2), encoding="utf-8")
    _write_correction_report(output_dir, history)
    return history


def rollback_revision(refine_dir: Path, target_revision: str) -> dict:
    """Roll back ``active_revision`` in a refine folder to an earlier preserved revision."""
    refine_dir = Path(refine_dir)
    history_path = refine_dir / "history.json"
    if not history_path.exists():
        raise ValueError(f"No history.json found in {refine_dir}")
    history = json.loads(history_path.read_text(encoding="utf-8"))
    valid = {r["revision"] for r in history["revisions"]}
    if target_revision not in valid:
        raise ValueError(f"Unknown revision {target_revision!r}; available: {sorted(valid)}")
    prev = history["active_revision"]
    history["active_revision"] = target_revision
    history.setdefault("rollbacks", []).append({
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "from": prev,
        "to": target_revision,
    })
    history_path.write_text(json.dumps(history, indent=2), encoding="utf-8")
    _write_correction_report(refine_dir, history)
    return history
