"""Facts and a waveform for the audio screen. Reads only."""

import numpy as np
import soundfile as sf

COLUMNS = 900


def describe(path):
    """Length and format, or None when libsndfile cannot read the file."""
    try:
        info = sf.info(path)
    except (sf.LibsndfileError, RuntimeError, OSError):
        return None
    return dict(duration_s=info.duration, rate=info.samplerate, channels=info.channels,
                format=info.format) if info.frames else None


def peaks(path):
    """The loudest sample in each of COLUMNS stretches, read in pieces."""
    size = max(1, -(-sf.info(path).frames // COLUMNS))
    return [round(float(np.abs(block).max(initial=0)), 3)
            for block in sf.blocks(path, blocksize=size, dtype="float32")]
