"""Tests for audio-based rhythmic analysis (Phase 1) and audio+MIDI fusion."""

import json
import math
from pathlib import Path
from types import SimpleNamespace

import mir_eval
import numpy as np
import pytest
import soundfile as sf

from scoreflow.__main__ import main
from scoreflow.audio_rhythm import (
    analyze_audio,
    compute_plp,
    compute_tempogram,
    extract_features,
)
from scoreflow.notation import quantize
from scoreflow.rhythm import infer_grid
from scoreflow.transcribe import run as transcribe_run

SR = 22050


def _synth_events(events, sr=SR, pad_s=0.4):
    """Synthesize (start_s, end_s, midi_pitch, amp) notes with realistic harmonic decay."""
    duration = max(e[1] for e in events) + pad_s
    buf = np.zeros(int(duration * sr), dtype=np.float64)
    for start_s, end_s, pitch, amp in events:
        s = max(0, int(round(start_s * sr)))
        e = max(s + 1, int(round(end_s * sr)))
        if e > len(buf):
            buf = np.pad(buf, (0, e - len(buf)))
        n = e - s
        t = np.arange(n, dtype=np.float64) / sr
        f0 = 440.0 * (2.0 ** ((pitch - 69.0) / 12.0))
        attack = 1.0 - np.exp(-t / 0.004)
        decay = np.exp(-t / 0.40)
        release = np.minimum(1.0, (n - np.arange(n)) / max(1.0, 0.015 * sr))
        wave = (
            np.sin(2.0 * np.pi * f0 * t)
            + 0.45 * np.sin(2.0 * np.pi * 2.0 * f0 * t) * np.exp(-t / 0.25)
            + 0.20 * np.sin(2.0 * np.pi * 3.0 * f0 * t) * np.exp(-t / 0.15)
        )
        buf[s:e] += amp * attack * decay * release * wave
    peak = float(np.max(np.abs(buf)))
    if peak > 0:
        buf = 0.75 * buf / peak
    return buf.astype(np.float32), sr


def _write_wav(path: Path, events):
    audio, sr = _synth_events(events)
    sf.write(path, audio, sr)
    return path


def test_superflux_suppresses_vibrato_relative_to_true_onsets():
    """SuperFlux max filter should respond strongly to attacks and weakly to sustained vibrato."""
    t = np.arange(int(3.0 * SR), dtype=np.float64) / SR
    # Note attack at t=0.2 s, followed by steady 6 Hz vibrato (±35 cents) from t=0.7..2.5 s.
    vib = np.where(t > 0.7, 0.02 * np.sin(2.0 * np.pi * 6.0 * t), 0.0)
    inst_freq = 440.0 * (1.0 + vib)
    phase = 2.0 * np.pi * np.cumsum(inst_freq) / SR
    env = np.where(t >= 0.2, 1.0 - np.exp(-np.maximum(0.0, t - 0.2) / 0.005), 0.0)
    sig = (0.6 * env * np.sin(phase)).astype(np.float32)

    feats = extract_features(sig, SR)
    times = feats["times"]
    onset = feats["onset_env"]
    attack_peak = float(np.max(onset[(times >= 0.15) & (times <= 0.30)]))
    vibrato_mean = float(np.mean(onset[(times >= 1.0) & (times <= 2.4)]))
    assert attack_peak > 0.8
    assert vibrato_mean < 0.15 * attack_peak


def test_hcdf_peaks_on_chord_changes_at_constant_loudness():
    """6D Tonnetz HCDF detects harmonic changes even without amplitude accents."""
    chords = [
        (0.0, 2.0, [48, 60, 64, 67]),  # C major
        (2.0, 4.0, [43, 59, 62, 67]),  # G major
        (4.0, 6.0, [45, 60, 64, 69]),  # A minor
        (6.0, 8.0, [41, 57, 60, 65]),  # F major
    ]
    events = [(a, b, p, 0.5) for a, b, pitches in chords for p in pitches]
    audio, sr = _synth_events(events)
    feats = extract_features(audio, sr)
    times, hcdf = feats["times"], feats["hcdf"]
    for boundary in (2.0, 4.0, 6.0):
        at_change = float(np.max(hcdf[np.abs(times - boundary) <= 0.15]))
        at_middle = float(np.mean(hcdf[np.abs(times - (boundary - 1.0)) <= 0.25]))
        assert at_change > at_middle * 2.0


@pytest.mark.parametrize("meter,quarters,qpm", [
    ("4/4", 4, 100),
    ("3/4", 3, 96),
    ("6/8", 3, 100),
])
def test_audio_rhythm_detects_tempo_meter_and_downbeats(tmp_path, meter, quarters, qpm):
    """Audio DSP detects tempo, meter (4/4, 3/4, 6/8) and downbeat alignment from WAV."""
    period = 60.0 / qpm
    progression = [
        (48, [60, 64, 67]),
        (43, [59, 62, 67]),
        (45, [60, 64, 69]),
        (41, [57, 60, 65]),
    ]
    events = []
    true_beats = []
    true_downbeats = []
    for bar in range(8):
        bass, triad = progression[bar % len(progression)]
        bar_t = 0.2 + bar * quarters * period
        true_downbeats.append(bar_t)
        for b in range(quarters):
            true_beats.append(bar_t + b * period)
        if meter == "6/8":
            # Compound duple: strong bass + chord on 0.0, secondary pulse on 1.5, eighths throughout.
            events.append((bar_t, bar_t + 1.45 * period, bass, 1.0))
            for step in range(6):
                t0 = bar_t + 0.5 * step * period
                amp = 0.95 if step == 0 else 0.72 if step == 3 else 0.42
                p = triad[step % len(triad)]
                events.append((t0, t0 + 0.42 * period, p, amp))
                if step == 3:
                    events.append((t0, t0 + 1.40 * period, bass + 7, 0.75))
        else:
            # Simple meter: strong bass + chord on beat 1, lighter accompaniment on beats 2..quarters.
            events.append((bar_t, bar_t + 1.8 * period, bass, 1.0))
            for b in range(quarters):
                t0 = bar_t + b * period
                amp = 0.95 if b == 0 else 0.48
                for p in (triad if b == 0 else [triad[b % len(triad)]]):
                    events.append((t0, t0 + 0.85 * period, p, amp))
                # Eighth-note subdivision on inner beats
                events.append((t0 + 0.5 * period, t0 + 0.90 * period, triad[(b + 1) % len(triad)] + 12, 0.35))

    wav = _write_wav(tmp_path / f"piece_{meter.replace('/', '_')}.wav", events)
    res = analyze_audio(wav)
    assert res["qpm"] == pytest.approx(qpm, rel=0.04)
    assert res["meter"] == meter
    beat_f1 = mir_eval.beat.f_measure(np.array(true_beats), np.array(res["beat_times"]), f_measure_threshold=0.07)
    db_f1 = mir_eval.beat.f_measure(np.array(true_downbeats), np.array(res["downbeat_times"]), f_measure_threshold=0.08)
    assert beat_f1 >= 0.90
    assert db_f1 >= 0.85
    for key in ("tempo", "beat", "meter", "downbeat", "overall"):
        assert 0.0 <= res["confidence"][key] <= 1.0


def test_audio_rhythm_tracks_rubato_tempo_drift(tmp_path):
    """PLP + DP beat tracker follows gradual rubato / ritardando in audio."""
    def clock(beat):
        # Smooth slowing from ~115 BPM down to ~82 BPM across 32 beats.
        return 0.25 + 0.52 * beat + 0.0032 * (beat ** 2)

    events = []
    true_beats = [clock(b) for b in range(32)]
    pitches = [60, 64, 67, 72]
    for b in range(32):
        t0, t1 = clock(b), clock(b + 1)
        amp = 1.0 if b % 4 == 0 else 0.55
        if b % 4 == 0:
            events.append((t0, clock(min(32, b + 4)) - 0.05, 48 + (b // 4) % 5, 0.95))
        events.append((t0, t1 - 0.03, pitches[b % 4], amp))
        mid = 0.5 * (t0 + t1)
        events.append((mid, t1 - 0.02, pitches[(b + 1) % 4] + 12, 0.35))

    wav = _write_wav(tmp_path / "rubato.wav", events)
    res = analyze_audio(wav, tempo="auto")
    assert res["tempo_followed"] is True
    beat_f1 = mir_eval.beat.f_measure(np.array(true_beats), np.array(res["beat_times"]), f_measure_threshold=0.07)
    assert beat_f1 >= 0.88


def test_audio_rhythm_recognizes_swing_vs_straight(tmp_path):
    """Audio analyzer detects triplet swing (~0.67 ratio) and does not flag straight eighths."""
    period = 0.5  # 120 BPM
    def make_wav(name, offbeat_frac):
        events = []
        for b in range(32):
            t0 = 0.2 + b * period
            if b % 4 == 0:
                events.append((t0, t0 + 1.8 * period, 48, 0.95))
            events.append((t0, t0 + 0.4 * period, 60 + (b % 5) * 2, 0.75))
            events.append((t0 + offbeat_frac * period, t0 + 0.95 * period, 67 + (b % 3), 0.55))
        return _write_wav(tmp_path / name, events)

    swung = analyze_audio(make_wav("swing.wav", 2.0 / 3.0), qpm=120.0, meter="4/4")
    straight = analyze_audio(make_wav("straight.wav", 0.5), qpm=120.0, meter="4/4")
    assert swung["swing"]["detected"] is True
    assert 0.60 <= swung["swing"]["ratio"] <= 0.72
    assert straight["swing"]["detected"] is False
    assert 0.45 <= straight["swing"]["ratio"] <= 0.55


def test_audio_fusion_rescues_uniform_velocity_midi_and_preserves_overrides(tmp_path):
    """Audio dynamics recover 3/4 downbeats on flat-velocity MIDI while manual flags always win."""
    period = 0.6  # 100 BPM
    events = []
    flat_notes = []
    for bar in range(8):
        for b in range(3):
            t0 = 0.2 + (bar * 3 + b) * period
            amp = 1.0 if b == 0 else 0.40
            p = 48 if b == 0 else 64
            events.append((t0, t0 + 0.52, p, amp))
            events.append((t0 + 0.3, t0 + 0.55, 67, 0.35))
            flat_notes.append(dict(id=len(flat_notes), track=0, part="Keys", is_drum=False,
                                   start_s=t0, end_s=t0 + 0.52, pitch=float(p), velocity=70))
            flat_notes.append(dict(id=len(flat_notes), track=0, part="Keys", is_drum=False,
                                   start_s=t0 + 0.3, end_s=t0 + 0.55, pitch=67.0, velocity=70))

    wav = _write_wav(tmp_path / "waltz.wav", events)
    ar = analyze_audio(wav)
    fused = infer_grid(flat_notes, audio_rhythm=ar)
    assert fused["rhythm_source"] == "audio+midi"
    assert fused["meter"] == "3/4"
    assert fused["qpm"] == pytest.approx(100.0, abs=2.0)
    assert fused["confidence"]["overall"] > 0.5

    # Manual overrides must take absolute precedence over both audio and MIDI.
    manual = infer_grid(flat_notes, qpm=120.0, phase=0.2, meter="4/4", key="G major", audio_rhythm=ar)
    assert manual["qpm"] == pytest.approx(120.0)
    assert manual["phase_s"] == pytest.approx(0.2)
    assert manual["meter"] == "4/4"
    assert manual["key"] == "G major"
    assert manual["confidence"]["tempo"] == 1.0
    assert manual["confidence"]["meter"] == 1.0
    assert manual["confidence"]["downbeat"] == 1.0
    assert manual["confidence"]["key"] == 1.0


def test_cli_rhythm_and_score_audio_options(tmp_path, capsys):
    """CLI `rhythm` command and `score --audio / --beat-tracker` work end-to-end."""
    period = 0.5  # 120 BPM
    events = [(0.1 + i * period, 0.1 + (i + 0.8) * period, 48 if i % 4 == 0 else 64, 1.0 if i % 4 == 0 else 0.45)
              for i in range(24)]
    wav = _write_wav(tmp_path / "beat.wav", events)
    assert main(["rhythm", str(wav)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["backend"] == "dsp"
    assert out["qpm"] == pytest.approx(120.0, rel=0.05)

    perf = tmp_path / "performance.json"
    notes = [dict(id=i, track=0, part="Keys", is_drum=False, start_s=a, end_s=b, pitch=float(p), velocity=70)
             for i, (a, b, p, _) in enumerate(events)]
    perf.write_text(json.dumps({"notes": notes}), encoding="utf-8")

    # Audio-assisted score
    assert main(["score", str(perf), "--audio", str(wav), "--beat-tracker", "auto"]) == 0
    report_path = Path(capsys.readouterr().out.strip())
    data = json.loads((report_path.parent / "score.json").read_text(encoding="utf-8"))
    assert data["rhythm"]["rhythm_source"] == "audio+midi"
    assert data["options"]["audio"] == "beat.wav"
    assert data["options"]["beat_tracker"] == "auto"
    assert "Rhythm confidence" in report_path.read_text(encoding="utf-8")

    # MIDI-only override ignores audio
    assert main(["score", str(perf), "--audio", str(wav), "--beat-tracker", "midi"]) == 0
    midi_report = Path(capsys.readouterr().out.strip())
    midi_data = json.loads((midi_report.parent / "score.json").read_text(encoding="utf-8"))
    assert midi_data["rhythm"]["rhythm_source"] == "midi"

    # Missing optional beat_this backend fails cleanly with exit status 2
    with pytest.raises(SystemExit) as exc:
        main(["score", str(perf), "--audio", str(wav), "--beat-tracker", "beat-this"])
    assert exc.value.code == 2
    assert "beat_this" in capsys.readouterr().err


def test_transcribe_embeds_audio_rhythm_in_performance_json(tmp_path):
    """transcribe.run() embeds compact audio_rhythm metadata automatically."""
    events = [(0.1 + i * 0.5, 0.1 + (i + 0.8) * 0.5, 60 + (i % 4), 0.9 if i % 4 == 0 else 0.5)
              for i in range(16)]
    wav = _write_wav(tmp_path / "take.wav", events)
    fake_infer = lambda audio: ([("Keys", 0, False, [(a, b, p, 80) for a, b, p, _ in events])], {})
    out_json = transcribe_run(wav, tmp_path / "pass-001", fake_infer, "basic-pitch", {"device": "cpu"})
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert "audio_rhythm" in payload
    assert payload["audio_rhythm"]["backend"] == "dsp"
    assert payload["audio_rhythm"]["qpm"] == pytest.approx(120.0, rel=0.05)
