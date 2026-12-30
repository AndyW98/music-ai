"""Synthetic audio-rhythm and audio+MIDI fusion benchmark. No models required.

Run from the checkout with:
    python -m tests.audio_rhythm_benchmark

IMPORTANT: This uses synthesized piano-like waveforms for controlled, offline
reproducibility. Do NOT treat these numbers as real-world recording accuracy;
use `python -m scoreflow eval-suite` with ASAP / MAESTRO / MusicNet for real audio.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import mir_eval
import numpy as np
import soundfile as sf

from scoreflow.audio_rhythm import analyze_audio
from scoreflow.export import write_score
from scoreflow.notation import quantize
from scoreflow.scorediff import read_score
from tests.notation_benchmark import examples as notation_examples

SR = 22050


def synth_piano(events: list[tuple[float, float, int, float]], sr: int = SR) -> tuple[np.ndarray, int]:
    """Synthesize (start_s, end_s, midi_pitch, amp) notes with harmonic decay."""
    dur = max(e[1] for e in events) + 0.45
    buf = np.zeros(int(dur * sr), dtype=np.float64)
    for start_s, end_s, pitch, amp in events:
        s = max(0, int(round(start_s * sr)))
        e = max(s + 1, int(round(end_s * sr)))
        if e > len(buf):
            buf = np.pad(buf, (0, e - len(buf)))
        n = e - s
        t = np.arange(n, dtype=np.float64) / sr
        f0 = 440.0 * (2.0 ** ((pitch - 69.0) / 12.0))
        env = (1.0 - np.exp(-t / 0.004)) * np.exp(-t / 0.42) * np.minimum(1.0, (n - np.arange(n)) / (0.015 * sr))
        wave = (
            np.sin(2.0 * np.pi * f0 * t)
            + 0.45 * np.sin(2.0 * np.pi * 2.0 * f0 * t) * np.exp(-t / 0.25)
            + 0.20 * np.sin(2.0 * np.pi * 3.0 * f0 * t) * np.exp(-t / 0.15)
        )
        buf[s:e] += amp * env * wave
    peak = float(np.max(np.abs(buf)))
    if peak > 0:
        buf = 0.72 * buf / peak
    return buf.astype(np.float32), sr


def musical_cases():
    """Controlled synthetic piano progressions with bass, harmony, steady & rubato timing."""
    chords = [
        (48, [60, 64, 67]),
        (43, [59, 62, 67]),
        (45, [60, 64, 69]),
        (41, [57, 60, 65]),
    ]
    for meter, quarters in (("4/4", 4), ("3/4", 3), ("6/8", 3)):
        for qpm in (76, 100, 132):
            period = 60.0 / qpm
            events, flat_notes, beats, downbeats = [], [], [], []
            for bar in range(8):
                bass, triad = chords[bar % len(chords)]
                bar_t = 0.2 + bar * quarters * period
                downbeats.append(bar_t)
                for b in range(quarters):
                    beats.append(bar_t + b * period)
                if meter == "6/8":
                    events.append((bar_t, bar_t + 1.45 * period, bass, 1.0))
                    flat_notes.append((bar_t, bar_t + 1.45 * period, bass))
                    for step in range(6):
                        t0 = bar_t + 0.5 * step * period
                        amp = 0.95 if step == 0 else 0.74 if step == 3 else 0.42
                        p = triad[step % len(triad)]
                        events.append((t0, t0 + 0.42 * period, p, amp))
                        flat_notes.append((t0, t0 + 0.42 * period, p))
                        if step == 3:
                            events.append((t0, t0 + 1.40 * period, bass + 7, 0.75))
                            flat_notes.append((t0, t0 + 1.40 * period, bass + 7))
                else:
                    events.append((bar_t, bar_t + 1.8 * period, bass, 1.0))
                    flat_notes.append((bar_t, bar_t + 1.8 * period, bass))
                    for b in range(quarters):
                        t0 = bar_t + b * period
                        amp = 0.95 if b == 0 else 0.48
                        ps = triad if b == 0 else [triad[b % len(triad)]]
                        for p in ps:
                            events.append((t0, t0 + 0.85 * period, p, amp))
                            flat_notes.append((t0, t0 + 0.85 * period, p))
                        events.append((t0 + 0.5 * period, t0 + 0.90 * period, triad[(b + 1) % len(triad)] + 12, 0.36))
                        flat_notes.append((t0 + 0.5 * period, t0 + 0.90 * period, triad[(b + 1) % len(triad)] + 12))
            yield f"{meter}@{qpm}", meter, qpm, events, flat_notes, beats, downbeats


def run_musical_audio_benchmark():
    beat_f1s, db_f1s = [], []
    tempo_ok = meter_ok = total = 0
    with TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for name, meter, qpm, events, _, beats, downbeats in musical_cases():
            total += 1
            wav = tmp / f"{name.replace('/', '_')}.wav"
            audio, sr = synth_piano(events)
            sf.write(wav, audio, sr)
            res = analyze_audio(wav)
            bf1 = mir_eval.beat.f_measure(np.array(beats), np.array(res["beat_times"]), f_measure_threshold=0.07)
            df1 = mir_eval.beat.f_measure(np.array(downbeats), np.array(res["downbeat_times"]), f_measure_threshold=0.08)
            beat_f1s.append(bf1)
            db_f1s.append(df1)
            tempo_ok += abs(res["qpm"] - qpm) / qpm <= 0.04
            meter_ok += res["meter"] == meter
    print(f"Synthetic piano progressions ({total} pieces, audio-only DSP):")
    print(f"  Tempo exact (±4%): {tempo_ok}/{total} | Meter: {meter_ok}/{total}")
    print(f"  Mean Beat F1 (±70 ms): {np.mean(beat_f1s):.2%} | Mean Downbeat F1 (±80 ms): {np.mean(db_f1s):.2%}")


def run_flat_velocity_audio_fusion(seed=904):
    hits = Counter()
    total = predicted = meters = 0
    with TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for idx, (meter, tempo, notes, truth) in enumerate(notation_examples(seed), 1):
            wav = tmp / f"drill_{idx}.wav"
            events = [(n["start_s"], n["end_s"], n["pitch"], (n["velocity"] / 127.0) ** 1.5) for n in notes]
            audio, sr = synth_piano(events)
            sf.write(wav, audio, sr)
            ar = analyze_audio(wav)
            flat_notes = [dict(n, velocity=70) for n in notes]
            args = SimpleNamespace(
                qpm=None, phase_s=None, meter=None, key=None, pickup_q=None,
                tempo="auto", beats=None, layout="parts", grid="auto",
                quantizer="context", reduce=False,
            )
            parts, lengths, rhythm = quantize(flat_notes, args, audio_rhythm=ar)
            out = tmp / f"s_{idx}"
            out.mkdir()
            xml = write_score(out, "drill", parts, lengths, rhythm, False)
            rows, _ = read_score(xml)
            meters += rhythm["meter"] == meter
            actual = [(n["pitch"], n["start"], n["end"], n["beat"]) for n in rows]
            total += len(truth)
            predicted += len(actual)
            for size in (2, 3, 4):
                def keys(rs):
                    return Counter(tuple(round(x, 7) for x in r[:size]) for r in rs)
                hits[size] += sum((keys(truth) & keys(actual)).values())
    print(f"Seed {seed} uniform-velocity MIDI + audio DSP fusion ({meters}/18 meters):")
    for size, label in enumerate(("pitch + onset", "+ duration", "+ beat"), 2):
        print(f"  {label} F1: {2 * hits[size] / (total + predicted):.2%}")


if __name__ == "__main__":
    run_musical_audio_benchmark()
    run_flat_velocity_audio_fusion(381)
    run_flat_velocity_audio_fusion(904)
