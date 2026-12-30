"""Run from the checkout with python -m tests.notation_benchmark. No models needed."""

from collections import Counter
from random import Random
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from scoreflow.export import write_score
from scoreflow.notation import quantize
from scoreflow.scorediff import read_score


def examples(seed):
    """Fixed original rhythm drills with known timing and small performance errors."""
    rng = Random(seed)
    for meter, quarters in (("4/4", 4), ("3/4", 3), ("6/8", 3)):
        for tempo in (72, 100, 140):
            for jitter in (.015, .045):
                period = 60 / tempo
                notes, truth = [], []
                for bar in range(8):
                    offset = 0
                    while offset < quarters:
                        length = min(rng.choice([.25, .5, .5, .75, 1]), quarters-offset)
                        if meter == "6/8" and offset < 1.5:
                            length = min(length, 1.5 - offset)
                        start = bar * quarters + offset
                        secondary = meter == "6/8" and offset == 1.5
                        if offset == 0 or secondary or rng.random() > .12:
                            attack = max(0, start * period + rng.uniform(-jitter, jitter))
                            release = (start + length) * period - rng.uniform(0, .06)
                            for pitch in rng.choice([(60,), (67,), (64, 67), (60, 64, 67)]):
                                when = attack + rng.uniform(0, .018)
                                notes.append(dict(id=len(notes), track=0, part="Keys", is_drum=False,
                                                  pitch=pitch, start_s=when, end_s=max(when+.03, release),
                                                  velocity=95 if offset == 0 else 80 if secondary else 65))
                                truth.append((pitch, start, start + length, offset))
                        offset += length
                yield meter, tempo, notes, truth


def run(mode, seed=381, flat=False):
    hits = Counter()
    total = predicted = meters = failures = 0
    for count, (meter, tempo, notes, truth) in enumerate(examples(seed), 1):
        if flat:
            for n in notes:
                n["velocity"] = 70
        known = mode != "auto"
        args = SimpleNamespace(qpm=tempo if known else None, phase_s=0 if known else None,
                               meter=meter if known else None, key=None, pickup_q=None,
                               tempo="steady" if known else "auto", beats=None, layout="parts",
                               grid="auto", quantizer="legacy" if mode == "legacy" else "context",
                               reduce=False)
        total += len(truth)
        try:
            parts, lengths, rhythm = quantize(notes, args)
            with TemporaryDirectory() as folder:
                xml = write_score(Path(folder), "Timing drill", parts, lengths, rhythm, False)
                rows, _ = read_score(xml)
        except ValueError as exc:
            print(mode, count, exc)
            failures += 1
            continue
        meters += rhythm["meter"] == meter
        actual = [(n["pitch"], n["start"], n["end"], n["beat"]) for n in rows]
        predicted += len(actual)
        for size in (2, 3, 4):
            def keys(rows):
                return Counter(tuple(round(x, 7) for x in r[:size]) for r in rows)
            hits[size] += sum((keys(truth) & keys(actual)).values())
    print(mode, f"{total} reference, {predicted} written, {meters}/{count} meters, {failures} failures")
    for size, label in enumerate(("pitch + onset", "+ duration", "+ beat"), 2):
        print(f"  {label} F1 {2 * hits[size] / (total+predicted):.2%}")


if __name__ == "__main__":
    for seed in (381, 904):
        print(f"Seed {seed}")
        for setting in ("auto", "context", "legacy"):
            run(setting, seed)
    print("Seed 904 with uniform velocity")
    run("auto", 904, flat=True)
