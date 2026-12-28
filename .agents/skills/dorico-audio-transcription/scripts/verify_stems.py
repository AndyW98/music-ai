#!/usr/bin/env python3
"""Check that a separation's stems add back up to the reference recording.

HTDemucs stems are a decomposition: vocals + drums + bass + other should equal
the input (correlation ~1.0, same RMS).  A low correlation means a wrong file
was copied, the stems came from a different track, or a stem is missing.

Usage:
    python verify_stems.py <reference.wav> <stems_folder>
"""
from __future__ import annotations

import os
import sys

import numpy as np
import soundfile as sf


def load_mono(path: str):
    data, rate = sf.read(path)
    if data.ndim > 1:
        data = data.mean(axis=1)
    return data, rate


def main() -> None:
    if len(sys.argv) < 3:
        raise SystemExit("usage: verify_stems.py <reference.wav> <stems_folder>")
    ref_path, stems_dir = sys.argv[1], sys.argv[2]
    ref, ref_rate = load_mono(ref_path)
    roles = ["vocals", "drums", "bass", "other"]
    total = np.zeros(len(ref))
    print("reference %s: %.2f s, %d Hz, rms %.4f" % (ref_path, len(ref) / ref_rate, ref_rate,
                                                    np.sqrt(np.mean(ref ** 2))))
    for role in roles:
        path = os.path.join(stems_dir, role + ".wav")
        if not os.path.exists(path):
            print("  %-7s MISSING" % role)
            continue
        data, rate = load_mono(path)
        if rate != ref_rate:
            # resample by simple decimation is wrong; just report and compare on the shorter length
            print("  %-7s %d Hz (reference %d Hz) — resample before comparing" % (role, rate, ref_rate))
        n = min(len(data), len(total))
        total[:n] += data[:n]
        print("  %-7s rms %.4f  peak %.3f  %.2f s" % (role, np.sqrt(np.mean(data ** 2)),
                                                     np.abs(data).max(), len(data) / rate))
    m = min(len(ref), len(total))
    corr = float(np.corrcoef(ref[:m], total[:m])[0, 1])
    print("corr(reference, sum of stems) = %.4f" % corr)
    print("rms reference %.4f  sum %.4f" % (np.sqrt(np.mean(ref[:m] ** 2)),
                                            np.sqrt(np.mean(total[:m] ** 2))))
    ok = corr > 0.99
    print("VERIFY", "OK" if ok else "FAILED — check the stems match this reference")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
