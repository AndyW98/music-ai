"""Tests for Phase 3 multi-model transcription ensemble."""

import json
from pathlib import Path

import pytest

from scoreflow.__main__ import main
from scoreflow.ensemble import ensemble_performances, write_ensemble
from scoreflow.evaluate import evaluate


def _write_perf(path: Path, engine: str, notes: list[dict], sha: str = "abc123"):
    payload = {
        "engine": engine,
        "source": "take.wav",
        "sha256": sha,
        "duration_s": 4.0,
        "rate": 44100,
        "notes": [
            dict(id=i, track=n.get("track", 0), part=n.get("part", "Piano"),
                 program=0, is_drum=n.get("is_drum", False),
                 start_s=n["start_s"], end_s=n["end_s"],
                 pitch=float(n["pitch"]), velocity=n.get("velocity", 80))
            for i, n in enumerate(notes)
        ],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_ensemble_matches_consensus_flags_overtones_and_preserves_repeats(tmp_path):
    # Truth: C4 at 0.0, rapid repeated C4 at 0.12, G4 at 0.5, E4 at 1.0
    truth = _write_perf(tmp_path / "truth.json", "truth", [
        {"start_s": 0.0, "end_s": 0.10, "pitch": 60},
        {"start_s": 0.12, "end_s": 0.45, "pitch": 60},
        {"start_s": 0.50, "end_s": 0.95, "pitch": 67},
        {"start_s": 1.00, "end_s": 1.50, "pitch": 64},
    ])
    # Model 1 (basic-pitch): catches all 4 + adds a spurious octave phantom C5 at 0.0 + stray phantom at 2.0
    m1 = _write_perf(tmp_path / "bp.json", "basic-pitch", [
        {"start_s": 0.005, "end_s": 0.10, "pitch": 60},
        {"start_s": 0.008, "end_s": 0.10, "pitch": 72},  # octave error (+12 above C4)
        {"start_s": 0.125, "end_s": 0.44, "pitch": 60},  # genuine rapid repeat
        {"start_s": 0.505, "end_s": 0.94, "pitch": 67},
        {"start_s": 1.005, "end_s": 1.48, "pitch": 64},
        {"start_s": 2.000, "end_s": 2.20, "pitch": 81},  # phantom
    ])
    # Model 2 (dettato): catches all 4 cleanly
    m2 = _write_perf(tmp_path / "det.json", "dettato", [
        {"start_s": 0.000, "end_s": 0.10, "pitch": 60},
        {"start_s": 0.120, "end_s": 0.45, "pitch": 60},
        {"start_s": 0.500, "end_s": 0.95, "pitch": 67},
        {"start_s": 1.000, "end_s": 1.50, "pitch": 64},
    ])

    # Strict mode keeps only consensus notes -> improves F1 over noisy model 1 while preserving rapid repeat.
    strict_path = write_ensemble([m1, m2], output=tmp_path / "out", instrument="piano", mode="strict")
    strict_data = json.loads(strict_path.read_text(encoding="utf-8"))
    assert len(strict_data["notes"]) == 4
    assert len(strict_data["uncertain_notes"]) == 2
    assert strict_data["info"]["octave_suspects"] >= 1
    assert all(n["confidence"] >= 0.8 for n in strict_data["notes"])

    f1_bp = evaluate(m1, truth)["pooled"]["onset_pitch"]["f1"]
    f1_ens = evaluate(strict_path, truth)["pooled"]["onset_pitch"]["f1"]
    assert f1_ens == pytest.approx(1.0)
    assert f1_ens > f1_bp

    # Faithful mode retains uncertain notes with lower confidence & review flags.
    faithful = ensemble_performances([m1, m2], instrument="piano", mode="faithful")
    assert len(faithful["notes"]) == 6
    octave_note = next(n for n in faithful["notes"] if round(n["pitch"]) == 72)
    assert "octave_error_suspect" in octave_note["review_flags"]
    assert octave_note["confidence"] < 0.5


def test_ensemble_detects_stem_leakage_and_rejects_mismatched_sha(tmp_path, capsys):
    m1 = _write_perf(tmp_path / "m1.json", "dettato", [
        {"start_s": 0.0, "end_s": 0.8, "pitch": 60, "part": "Vocals", "track": 0},
        {"start_s": 0.01, "end_s": 0.8, "pitch": 60, "part": "Other", "track": 1},  # leakage duplicate
    ])
    m2 = _write_perf(tmp_path / "m2.json", "basic-pitch", [
        {"start_s": 0.0, "end_s": 0.8, "pitch": 60, "part": "Vocals", "track": 0},
    ])
    res = ensemble_performances([m1, m2], mode="balanced")
    assert res["info"]["leakage_duplicates"] >= 1
    assert len(res["notes"]) == 1  # duplicate collapsed in balanced mode

    # CLI test + mismatched fingerprint check
    other = _write_perf(tmp_path / "other.json", "dettato", [{"start_s": 0.0, "end_s": 0.5, "pitch": 60}], sha="diff999")
    with pytest.raises(ValueError, match="fingerprints differ"):
        ensemble_performances([m1, other])

    assert main(["ensemble", str(m1), str(m2), "--mode", "balanced", "--output", str(tmp_path / "cli_out")]) == 0
    out_json = Path(capsys.readouterr().out.strip())
    assert out_json.name == "performance.json" and (out_json.parent / "ensemble-report.md").is_file()
