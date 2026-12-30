"""Tests for Phase 2 reproducible real-world evaluation suite and dataset adapters."""

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pretty_midi
import pytest
import soundfile as sf

from scoreflow.__main__ import main
from scoreflow.eval_suite import (
    DATASET_CATALOG,
    build_asap_manifest,
    build_maestro_manifest,
    build_slakh_manifest,
    evaluate_performance_detailed,
    paired_bootstrap_ci,
    read_reference_beats,
    run_eval_suite,
    validate_manifest,
)
from scoreflow.export import write_score
from scoreflow.notation import quantize


def _write_midi(path: Path, notes: list[tuple[float, float, int, int]]):
    midi = pretty_midi.PrettyMIDI(resolution=960)
    inst = pretty_midi.Instrument(0, name="Piano")
    for start, end, pitch, vel in notes:
        inst.notes.append(pretty_midi.Note(vel, pitch, start, end))
    midi.instruments.append(inst)
    midi.write(str(path))
    return path


def _synth_wav(path: Path, notes: list[tuple[float, float, int, int]], sr: int = 22050):
    dur = max(e for _, e, _, _ in notes) + 0.4
    buf = np.zeros(int(dur * sr), dtype=np.float64)
    for start, end, pitch, vel in notes:
        s, e = int(start * sr), int(end * sr)
        n = max(1, e - s)
        t = np.arange(n, dtype=np.float64) / sr
        f0 = 440.0 * (2.0 ** ((pitch - 69.0) / 12.0))
        amp = (vel / 127.0) ** 1.5
        env = (1.0 - np.exp(-t / 0.004)) * np.exp(-t / 0.4)
        buf[s:s + n] += amp * env * (np.sin(2 * np.pi * f0 * t) + 0.4 * np.sin(4 * np.pi * f0 * t))
    peak = float(np.max(np.abs(buf)))
    if peak > 0:
        buf = 0.7 * buf / peak
    sf.write(path, buf.astype(np.float32), sr)
    return path


def _write_reference_score(folder: Path, notes: list[dict], qpm: float = 100.0, meter: str = "4/4"):
    folder.mkdir(parents=True, exist_ok=True)
    args = SimpleNamespace(
        qpm=qpm, phase_s=0.0, meter=meter, key="C major", pickup_q=None,
        tempo="steady", beats=None, layout="piano", grid="auto",
        quantizer="context", reduce=False,
    )
    parts, lengths, rhythm = quantize(notes, args)
    return write_score(folder, "Reference", parts, lengths, rhythm, piano=True)


def test_dataset_catalog_covers_all_six_datasets():
    expected = {"ASAP", "MAESTRO", "MAPS", "MusicNet", "GiantMIDI-Piano", "Slakh2100"}
    assert set(DATASET_CATALOG) == expected
    assert "score_musicxml" in DATASET_CATALOG["ASAP"]["modalities"]
    assert DATASET_CATALOG["MAESTRO"]["commercial_use"] is False
    assert DATASET_CATALOG["Slakh2100"]["commercial_use"] is True


def test_validate_manifest_rejects_dev_held_out_leakage():
    good = {
        "entries": [
            {"id": "a1", "piece_id": "Bach::Prelude1", "split": "dev"},
            {"id": "a2", "piece_id": "Bach::Prelude1", "split": "dev"},
            {"id": "b1", "piece_id": "Chopin::Nocturne9_2", "split": "held_out"},
        ]
    }
    assert validate_manifest(good) is good

    leaked = {
        "entries": [
            {"id": "a1", "piece_id": "Bach::Prelude1", "split": "dev"},
            {"id": "a2", "piece_id": "Bach::Prelude1", "split": "held_out"},
        ]
    }
    with pytest.raises(ValueError, match="Data leakage"):
        validate_manifest(leaked)


def test_evaluate_performance_detailed_counts_octave_missing_phantom(tmp_path):
    truth_notes = [
        (0.0, 0.5, 60, 80),  # exact match
        (0.5, 1.0, 64, 80),  # octave error (+12 in pred)
        (1.0, 1.5, 67, 80),  # missing in pred
        (1.5, 2.0, 72, 80),  # exact match
    ]
    pred_notes = [
        (0.01, 0.49, 60, 70),  # exact match
        (0.51, 0.99, 76, 70),  # +12 semitones octave error
        (1.50, 2.00, 72, 70),  # exact match
        (2.50, 3.00, 55, 70),  # phantom note
    ]
    truth = _write_midi(tmp_path / "truth.mid", truth_notes)
    pred = _write_midi(tmp_path / "pred.mid", pred_notes)
    metrics = evaluate_performance_detailed(pred, truth)
    assert metrics["truth_notes"] == 4
    assert metrics["predicted_notes"] == 4
    assert metrics["matched_notes"] == 2
    assert metrics["missing_notes"] == 2
    assert metrics["phantom_notes"] == 2
    assert metrics["octave_errors"] == 1
    assert metrics["octave_error_rate"] == pytest.approx(0.25)
    assert metrics["onset_pitch"]["f1"] == pytest.approx(0.5)
    assert metrics["onset_pitch_offset"]["f1"] == pytest.approx(0.5)


def test_read_reference_beats_supports_csv_and_asap_tsv(tmp_path):
    csv_path = tmp_path / "beats.csv"
    csv_path.write_text("time_s,downbeat\n0.0,1\n0.5,0\n1.0,0\n1.5,0\n2.0,1\n", encoding="utf-8")
    beats, dbs, meter = read_reference_beats(csv_path)
    assert beats == [0.0, 0.5, 1.0, 1.5, 2.0]
    assert dbs == [0.0, 2.0]
    assert meter is None

    tsv_path = tmp_path / "perf_annotations.txt"
    tsv_path.write_text(
        "0.1000\t0.1000\tdb,3/4,0\n"
        "0.7000\t0.7000\tb\n"
        "1.3000\t1.3000\tb\n"
        "1.9000\t1.9000\tdb\n",
        encoding="utf-8",
    )
    beats2, dbs2, meter2 = read_reference_beats(tsv_path)
    assert beats2 == [0.1, 0.7, 1.3, 1.9]
    assert dbs2 == [0.1, 1.9]
    assert meter2 == "3/4"


def test_asap_maestro_slakh_manifest_builders(tmp_path):
    # Fake ASAP layout
    asap = tmp_path / "asap"
    for comp, title, folder in [("Bach", "Prelude 1", "Bach/P1"), ("Chopin", "Waltz", "Chopin/W1")]:
        d = asap / folder
        d.mkdir(parents=True)
        _write_midi(d / "perf.mid", [(0.0, 0.5, 60, 80)])
        (d / "xml_score.musicxml").write_text("<score-partwise/>", encoding="utf-8")
        (d / "perf_annotations.txt").write_text("0.0\t0.0\tdb,4/4,0\n0.5\t0.5\tb\n", encoding="utf-8")
    (asap / "metadata.csv").write_text(
        "composer,title,midi_performance,audio_performance,xml_score,performance_annotations\n"
        "Bach,Prelude 1,Bach/P1/perf.mid,,Bach/P1/xml_score.musicxml,Bach/P1/perf_annotations.txt\n"
        "Chopin,Waltz,Chopin/W1/perf.mid,,Chopin/W1/xml_score.musicxml,Chopin/W1/perf_annotations.txt\n",
        encoding="utf-8",
    )
    asap_m = build_asap_manifest(asap, held_out_ratio=0.5, seed=7)
    assert asap_m["dataset"] == "ASAP"
    assert {e["split"] for e in asap_m["entries"]} == {"dev", "held_out"}

    # Fake MAESTRO layout
    maestro = tmp_path / "maestro"
    (maestro / "2018").mkdir(parents=True)
    _write_midi(maestro / "2018/val.mid", [(0.0, 0.5, 60, 80)])
    _write_midi(maestro / "2018/test.mid", [(0.0, 0.5, 64, 80)])
    (maestro / "maestro-v3.0.0.csv").write_text(
        "canonical_composer,canonical_title,split,year,midi_filename,audio_filename,duration\n"
        "Bach,Partita,validation,2018,2018/val.mid,,10.0\n"
        "Mozart,Sonata,test,2018,2018/test.mid,,12.0\n",
        encoding="utf-8",
    )
    maestro_m = build_maestro_manifest(maestro)
    assert {e["split"] for e in maestro_m["entries"]} == {"dev", "held_out"}

    # Fake Slakh2100 layout
    slakh = tmp_path / "slakh"
    for split_dir, name in [("validation", "Track00001"), ("test", "Track00002")]:
        td = slakh / split_dir / name
        td.mkdir(parents=True)
        _write_midi(td / "all_src.mid", [(0.0, 0.5, 60, 80)])
    slakh_m = build_slakh_manifest(slakh)
    assert {e["split"] for e in slakh_m["entries"]} == {"dev", "held_out"}


def test_end_to_end_eval_suite_cli_and_report(tmp_path, capsys):
    """Run eval-suite end-to-end across dev and held_out items with audio, MIDI, beats and MusicXML."""
    period = 0.6  # 100 BPM
    entries = []
    for idx, (split, piece, meter, quarters) in enumerate([
        ("dev", "Piece::FourFour", "4/4", 4),
        ("held_out", "Piece::ThreeFour", "3/4", 3),
    ], 1):
        sub = tmp_path / f"item_{idx}"
        sub.mkdir()
        raw_notes = []
        perf_dicts = []
        beat_rows = ["time_s,downbeat"]
        for bar in range(6):
            for b in range(quarters):
                t0 = (bar * quarters + b) * period
                beat_rows.append(f"{t0:.4f},{1 if b == 0 else 0}")
                vel = 100 if b == 0 else 65
                if b == 0:
                    raw_notes.append((t0, t0 + 1.8 * period, 48, vel))
                    perf_dicts.append(dict(id=len(perf_dicts), track=0, part="Piano", is_drum=False,
                                           start_s=t0, end_s=t0 + 1.8 * period, pitch=48.0, velocity=70))
                p = 60 + (b % 3) * 4
                raw_notes.append((t0, t0 + 0.85 * period, p, vel))
                perf_dicts.append(dict(id=len(perf_dicts), track=0, part="Piano", is_drum=False,
                                       start_s=t0, end_s=t0 + 0.85 * period, pitch=float(p), velocity=70))

        wav = _synth_wav(sub / "audio.wav", raw_notes)
        truth_mid = _write_midi(sub / "truth.mid", raw_notes)
        pred_json = sub / "pred.json"
        pred_json.write_text(json.dumps({"notes": perf_dicts}), encoding="utf-8")
        beats_csv = sub / "beats.csv"
        beats_csv.write_text("\n".join(beat_rows) + "\n", encoding="utf-8")
        truth_xml = _write_reference_score(sub / "ref_score", perf_dicts, qpm=100.0, meter=meter)
        entries.append({
            "id": f"ex-{idx}",
            "piece_id": piece,
            "split": split,
            "layout": "piano",
            "audio": str(wav),
            "performance_truth": str(truth_mid),
            "performance_pred": str(pred_json),
            "score_truth": str(truth_xml),
            "beats_truth": str(beats_csv),
            "meter_truth": meter,
            "qpm_truth": 100.0,
        })

    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps({"dataset": "test-corpus", "entries": entries}), encoding="utf-8")

    assert main(["datasets"]) == 0
    catalog_out = json.loads(capsys.readouterr().out)
    assert "ASAP" in catalog_out

    out_dir = tmp_path / "outputs"
    assert main(["eval-suite", str(manifest_path), "--output", str(out_dir)]) == 0
    report_path = Path(capsys.readouterr().out.strip())
    assert report_path.name == "suite-report.md" and report_path.is_file()
    md = report_path.read_text(encoding="utf-8")
    assert "Split: `dev`" in md and "Split: `held_out`" in md
    assert "Octave errors" in md and "Estimated edits per 100 notes" in md

    data = json.loads((report_path.parent / "suite-report.json").read_text(encoding="utf-8"))
    for s in ("dev", "held_out"):
        agg = data["splits"][s]
        assert agg["count"] == 1
        assert agg["performance"]["macro_onset_f1"] == pytest.approx(1.0)
        assert agg["rhythm"]["meter_accuracy"] == pytest.approx(1.0)
        assert agg["rhythm"]["tempo_exact_rate"] == pytest.approx(1.0)
        assert agg["score"]["attacks_f1"] >= 0.95
        assert agg["score"]["staff_accuracy"] >= 0.95


def test_paired_bootstrap_ci():
    ci = paired_bootstrap_ci([0.70, 0.72, 0.68, 0.75], [0.85, 0.88, 0.84, 0.90], n_resamples=500, seed=1)
    assert ci["mean_delta"] == pytest.approx(0.155, abs=0.001)
    assert ci["ci95_low"] > 0.10
    assert ci["ci95_high"] <= 0.17
