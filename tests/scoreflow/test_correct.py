"""Tests for Phase 7 polyphonic audio-vs-score verification, correction loop, and rollback."""

import json

import numpy as np
import pytest
import soundfile

import compare as _compare
from scoreflow import __main__ as cli
from scoreflow.correct import (
    compare_polyphonic_audio,
    refine_score,
    rollback_revision,
)


def _make_polyphonic_wav(path, notes, end_s=3.0, sr=22050):
    audio = _compare.synthesize(notes, end_s, rate=sr)
    soundfile.write(path, audio, sr)
    return audio, sr


def _perf_note(nid, start_s, end_s, pitch, velocity=85, confidence=0.9):
    return {
        "id": nid,
        "track": 0,
        "part": "Piano",
        "is_drum": False,
        "pitch": int(pitch),
        "start_s": float(start_s),
        "end_s": float(end_s),
        "velocity": int(velocity),
        "confidence": float(confidence),
    }


def test_polyphonic_comparison_high_score_on_matching_chords():
    # Polyphonic C-major -> G-major progression (4 simultaneous voices).
    truth = [
        {"start_s": 0.0, "end_s": 1.0, "pitch": 48},
        {"start_s": 0.0, "end_s": 1.0, "pitch": 60},
        {"start_s": 0.0, "end_s": 1.0, "pitch": 64},
        {"start_s": 0.0, "end_s": 1.0, "pitch": 67},
        {"start_s": 1.0, "end_s": 2.0, "pitch": 43},
        {"start_s": 1.0, "end_s": 2.0, "pitch": 59},
        {"start_s": 1.0, "end_s": 2.0, "pitch": 62},
        {"start_s": 1.0, "end_s": 2.0, "pitch": 67},
    ]
    sr = 22050
    orig = _compare.synthesize(truth, 2.5, rate=sr)
    perf_notes = [_perf_note(i + 1, n["start_s"], n["end_s"], n["pitch"]) for i, n in enumerate(truth)]

    good = compare_polyphonic_audio(orig, sr, orig, sr, perf_notes)
    assert good["overall_score"] >= 0.90
    assert good["semitone_cosine"] >= 0.95
    assert good["chroma_cosine"] >= 0.95
    assert good["discrepancies"]["unsupported_phantom"] == []

    # Corrupt render with an unsupported phantom chord (F# major) -> score drops sharply
    bad_notes = [_perf_note(1, 0.0, 1.0, 66), _perf_note(2, 0.0, 1.0, 70), _perf_note(3, 0.0, 1.0, 73)]
    bad_render = _compare.synthesize(bad_notes, 2.5, rate=sr)
    bad = compare_polyphonic_audio(orig, sr, bad_render, sr, bad_notes)
    assert bad["overall_score"] < good["overall_score"] - 0.30
    assert len(bad["discrepancies"]["unsupported_phantom"]) >= 2


def test_refine_prunes_phantom_and_fixes_octave_and_allows_rollback(tmp_path):
    # True polyphonic audio: C major chord (C3, C4, E4, G4) for 2 beats + F major (F2, C4, F4, A4) for 2 beats.
    truth = [
        {"start_s": 0.0, "end_s": 1.0, "pitch": 48},
        {"start_s": 0.0, "end_s": 1.0, "pitch": 60},
        {"start_s": 0.0, "end_s": 1.0, "pitch": 64},
        {"start_s": 0.0, "end_s": 1.0, "pitch": 67},
        {"start_s": 1.0, "end_s": 2.0, "pitch": 41},
        {"start_s": 1.0, "end_s": 2.0, "pitch": 60},
        {"start_s": 1.0, "end_s": 2.0, "pitch": 65},
        {"start_s": 1.0, "end_s": 2.0, "pitch": 69},
    ]
    wav = tmp_path / "poly.wav"
    _make_polyphonic_wav(wav, truth, end_s=2.4)

    # Corrupted initial transcription:
    # - Note 3 (E4=64) has an octave error -> placed at E5 (76)
    # - Extra phantom note F#4 (66) during bar 1 that does not exist in audio
    corrupted = [
        _perf_note(1, 0.0, 1.0, 48),
        _perf_note(2, 0.0, 1.0, 60),
        _perf_note(3, 0.0, 1.0, 76),  # octave-up error (true pitch 64)
        _perf_note(4, 0.0, 1.0, 67),
        _perf_note(5, 0.0, 1.0, 66, confidence=0.45),  # phantom note F#4
        _perf_note(6, 1.0, 2.0, 41),
        _perf_note(7, 1.0, 2.0, 60),
        _perf_note(8, 1.0, 2.0, 65),
        _perf_note(9, 1.0, 2.0, 69),
    ]
    perf = tmp_path / "performance.json"
    orig_perf_text = json.dumps({"notes": corrupted}, indent=2)
    perf.write_text(orig_perf_text, encoding="utf-8")

    out_dir = tmp_path / "refine_run"
    history = refine_score(
        wav,
        perf,
        out_dir,
        max_iterations=3,
        min_improvement=0.005,
        score_options={"qpm": 120.0, "meter": "4/4", "phase_s": 0.0, "key": "C major"},
    )

    # Original files must remain completely untouched
    assert perf.read_text(encoding="utf-8") == orig_perf_text

    # At least one improvement accepted and strictly improved verification score
    assert len(history["revisions"]) >= 2
    base_score = history["revisions"][0]["verification"]["overall_score"]
    final_score = history["revisions"][-1]["verification"]["overall_score"]
    assert final_score > base_score
    assert (out_dir / "correction-report.md").exists()
    assert (out_dir / "revision-000" / "performance.json").exists()
    assert (out_dir / history["active_revision"] / "performance.json").exists()

    # Rollback to revision-000 preserves later revisions and updates active_revision
    rolled = rollback_revision(out_dir, "revision-000")
    assert rolled["active_revision"] == "revision-000"
    assert len(rolled["rollbacks"]) == 1
    assert (out_dir / "revision-001" / "performance.json").exists()


def test_refine_and_rollback_cli(tmp_path):
    truth = [
        {"start_s": 0.0, "end_s": 1.0, "pitch": 60},
        {"start_s": 0.0, "end_s": 1.0, "pitch": 64},
        {"start_s": 0.0, "end_s": 1.0, "pitch": 67},
    ]
    wav = tmp_path / "triad.wav"
    _make_polyphonic_wav(wav, truth, end_s=1.4)

    # Add a clear phantom note C#5 (73)
    notes = [
        _perf_note(1, 0.0, 1.0, 60),
        _perf_note(2, 0.0, 1.0, 64),
        _perf_note(3, 0.0, 1.0, 67),
        _perf_note(4, 0.0, 1.0, 73, confidence=0.40),
    ]
    perf = tmp_path / "performance.json"
    perf.write_text(json.dumps({"notes": notes}), encoding="utf-8")
    out = tmp_path / "out"

    rc = cli.main([
        "refine", str(wav), str(perf), "--output", str(out),
        "--qpm", "120", "--meter", "4/4", "--phase-s", "0", "--key", "C major",
    ])
    assert rc == 0
    refine_dirs = sorted(p for p in out.iterdir() if p.is_dir() and p.name.startswith("refine-"))
    assert len(refine_dirs) == 1
    rc2 = cli.main(["rollback", str(refine_dirs[0]), "--to", "revision-000"])
    assert rc2 == 0
    hist = json.loads((refine_dirs[0] / "history.json").read_text(encoding="utf-8"))
    assert hist["active_revision"] == "revision-000"
