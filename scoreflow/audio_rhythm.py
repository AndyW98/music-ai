"""Audio-based rhythmic analysis: onset flux, tempograms, beats, meter, and downbeats.

Implements established MIR signal-processing methods using NumPy, SciPy and soundfile:
- Log-filtered SuperFlux onset strength with vibrato suppression (Böck & Widmer, DAFx 2013)
- Linear/power-law acoustic energy flux to preserve musical dynamic accents for downbeats
- Multi-band onset envelopes (full, bass, high) for downbeat and subdivision cues (Klapuri et al., 2006)
- 6D Tonnetz Harmonic Change Detection Function (Harte, Sandler & Gasser, AMCMM 2006)
- High-resolution hybrid Fourier + autocorrelation tempogram and PLP (Grosche & Müller, 2011)
- Dynamic programming beat tracking for steady and rubato audio (Ellis, 2007)
- Optional neural beat tracker backend (`beat_this`, Foscarin et al., ISMIR 2024) when installed
"""

from __future__ import annotations

import hashlib
import math
from pathlib import Path

import numpy as np
from scipy.ndimage import gaussian_filter1d, maximum_filter1d, uniform_filter1d
from scipy.signal import find_peaks, stft
import soundfile as sf

from .beats import beat_at, time_at

HOP_S = 0.01  # 100 Hz feature frame rate (10 ms hop)
MIN_DURATION_S = 0.5

# Harte, Sandler & Gasser (2006) 6D Tonnetz projection matrix from 12-bin chroma (C=0..B=11).
_PITCH_CLASSES = np.arange(12, dtype=np.float64)
TONNETZ_PHI = np.vstack([
    1.0 * np.sin(7.0 * np.pi * _PITCH_CLASSES / 6.0),
    1.0 * np.cos(7.0 * np.pi * _PITCH_CLASSES / 6.0),
    1.0 * np.sin(3.0 * np.pi * _PITCH_CLASSES / 2.0),
    1.0 * np.cos(3.0 * np.pi * _PITCH_CLASSES / 2.0),
    0.5 * np.sin(2.0 * np.pi * _PITCH_CLASSES / 3.0),
    0.5 * np.cos(2.0 * np.pi * _PITCH_CLASSES / 3.0),
])


def _file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_mono(path: Path | str, start_s: float = 0.0, end_s: float | None = None):
    """Read an audio file (or excerpt) as float32 mono and return ``(samples, samplerate)``."""
    path = Path(path)
    info = sf.info(path)
    if not info.frames:
        raise ValueError(f"Empty audio file: {path.name}")
    sr = int(info.samplerate)
    start_frame = max(0, round(start_s * sr))
    stop_frame = info.frames if end_s is None else min(info.frames, round(end_s * sr))
    if stop_frame <= start_frame:
        raise ValueError("Selected audio range is empty")
    samples, sr = sf.read(path, start=start_frame, stop=stop_frame, dtype="float32", always_2d=True)
    mono = samples.mean(axis=1).astype(np.float32, copy=False)
    return mono, int(sr)


def semitone_filterbank(freqs: np.ndarray, midi_low: int = 24, n_bins: int = 84) -> np.ndarray:
    """Triangular semitone filterbank covering ``n_bins`` semitones starting at ``midi_low`` (C1)."""
    df = float(freqs[1] - freqs[0]) if len(freqs) > 1 else 1.0
    midis = np.arange(midi_low - 1, midi_low + n_bins + 1, dtype=np.float64)
    centers = 440.0 * (2.0 ** ((midis - 69.0) / 12.0))
    fb = np.zeros((n_bins, len(freqs)), dtype=np.float64)
    for idx in range(n_bins):
        left, center, right = centers[idx], centers[idx + 1], centers[idx + 2]
        lo = min(left, center - 1.1 * df)
        hi = max(right, center + 1.1 * df)
        up = (freqs - lo) / max(center - lo, 1e-9)
        down = (hi - freqs) / max(hi - center, 1e-9)
        weights = np.maximum(0.0, np.minimum(up, down))
        total = weights.sum()
        if total > 0:
            fb[idx] = weights / total
    return fb


def _robust_normalize(curve: np.ndarray) -> np.ndarray:
    """Robustly scale a nonnegative curve so typical peaks sit near 1.0."""
    arr = np.asarray(curve, dtype=np.float64)
    if arr.size == 0:
        return arr
    peak = float(np.max(arr))
    if peak <= 1e-12:
        return np.zeros_like(arr)
    pos = arr[arr > 0]
    p95 = float(np.percentile(pos, 95)) if pos.size else peak
    scale = max(p95, peak * 0.25, 1e-9)
    return np.clip(arr / scale, 0.0, 3.0)


def _subtract_baseline(curve: np.ndarray, win_frames: int) -> np.ndarray:
    if len(curve) < 4:
        return np.maximum(0.0, curve)
    baseline = uniform_filter1d(curve, size=max(3, win_frames), mode="nearest")
    return np.maximum(0.0, curve - 0.85 * baseline)


def extract_features(samples: np.ndarray, sr: int, hop_s: float = HOP_S) -> dict:
    """Extract SuperFlux onset envelopes, dynamic energy flux, bass flux, chromagram and HCDF."""
    samples = np.asarray(samples, dtype=np.float64)
    if samples.ndim != 1 or samples.size < 64:
        raise ValueError("Audio signal is too short for rhythmic analysis")
    hop = max(1, round(sr * hop_s))
    actual_hop_s = hop / sr
    nperseg = 1 << max(8, (round(sr * 0.046) - 1).bit_length())
    nperseg = min(nperseg, samples.size)
    nfft = max(nperseg * 2, 2048)
    noverlap = max(0, nperseg - hop)
    freqs, times, zxx = stft(
        samples, fs=sr, window="hann", nperseg=nperseg, noverlap=noverlap, nfft=nfft,
        boundary="zeros", padded=True,
    )
    mag = np.abs(zxx)
    fb = semitone_filterbank(freqs, midi_low=24, n_bins=84)
    semi = fb @ mag  # (84, T)
    log_semi = np.log1p(100.0 * semi)

    # SuperFlux (Böck & Widmer, DAFx 2013): frequency-axis max filter suppresses vibrato.
    max_filt = maximum_filter1d(log_semi, size=3, axis=0, mode="nearest")
    lag = min(2, max(1, log_semi.shape[1] - 1))
    flux_mat = np.zeros_like(log_semi)
    flux_mat[:, lag:] = np.maximum(0.0, log_semi[:, lag:] - max_filt[:, :-lag])

    # Linear/magnitude spectral flux preserves real acoustic dynamic accents (loud vs soft attacks)
    # that logarithmic compression compresses away.
    lin_max = maximum_filter1d(semi, size=3, axis=0, mode="nearest")
    lin_flux_mat = np.zeros_like(semi)
    lin_flux_mat[:, lag:] = np.maximum(0.0, semi[:, lag:] - lin_max[:, :-lag])

    base_win = max(5, round(0.30 / actual_hop_s))
    onset_env = _robust_normalize(_subtract_baseline(flux_mat.mean(axis=0), base_win))
    energy_flux = _robust_normalize(_subtract_baseline(lin_flux_mat.mean(axis=0), base_win))
    bass_onset_env = _robust_normalize(_subtract_baseline(flux_mat[:36].mean(axis=0), base_win))
    bass_energy_flux = _robust_normalize(_subtract_baseline(lin_flux_mat[:36].mean(axis=0), base_win))
    high_onset_env = _robust_normalize(_subtract_baseline(flux_mat[48:].mean(axis=0), base_win))
    bass_energy = semi[:36].mean(axis=0)

    # RMS frame loudness envelope (preserves true dynamic accent height at note attacks).
    rms_env = np.sqrt(np.mean(mag ** 2, axis=0))
    rms_max = float(np.max(rms_env))
    if rms_max > 1e-12:
        rms_env = rms_env / rms_max

    # 12-bin chromagram folded across 7 octaves (C1..B7).
    chroma = semi.reshape(7, 12, -1).sum(axis=0)
    norms = np.linalg.norm(chroma, axis=0, keepdims=True)
    chroma_norm = chroma / np.maximum(norms, 1e-8)

    # Harmonic Change Detection Function (Harte, Sandler & Gasser, 2006).
    tonnetz = TONNETZ_PHI @ chroma_norm  # (6, T)
    sigma = max(1.0, 0.08 / actual_hop_s)
    smooth = gaussian_filter1d(tonnetz, sigma=sigma, axis=1, mode="nearest")
    hcdf_raw = np.zeros(smooth.shape[1], dtype=np.float64)
    if smooth.shape[1] >= 3:
        hcdf_raw[1:-1] = np.linalg.norm(smooth[:, 2:] - smooth[:, :-2], axis=0)
    hcdf = _robust_normalize(_subtract_baseline(hcdf_raw, max(7, round(0.50 / actual_hop_s))))

    return {
        "times": times,
        "hop_s": actual_hop_s,
        "onset_env": onset_env,
        "energy_flux": energy_flux,
        "bass_onset_env": bass_onset_env,
        "bass_energy_flux": bass_energy_flux,
        "high_onset_env": high_onset_env,
        "bass_energy": bass_energy,
        "rms_env": rms_env,
        "chroma": chroma_norm,
        "hcdf": hcdf,
    }


def _tempo_prior(bpms: np.ndarray, center: float = 105.0, width: float = 0.85) -> np.ndarray:
    """Gentle log-normal tactus prior centered near 105 BPM (Moelants, 2002)."""
    return np.exp(-0.5 * (np.log2(np.maximum(bpms, 1.0) / center) / width) ** 2)


def compute_tempogram(
    onset_env: np.ndarray,
    hop_s: float = HOP_S,
    bpm_min: float = 40.0,
    bpm_max: float = 220.0,
    win_s: float = 6.0,
    frame_hop_s: float = 0.25,
) -> dict:
    """Compute high-resolution global spectrum, windowed Fourier tempogram, autocorrelation and hybrid curve."""
    env = np.asarray(onset_env, dtype=np.float64)
    n_frames = len(env)
    bpms = np.arange(bpm_min, bpm_max + 0.25, 0.5, dtype=np.float64)
    freqs_hz = bpms / 60.0

    # High-resolution zero-padded global FFT of the onset envelope (exact BPM peak resolution
    # even on short 8-15 second excerpts, plus harmonic summation 1x + 0.5*2x + 0.25*4x).
    fft_size = 1 << max(15, (n_frames * 8).bit_length())
    env_win = env * np.hanning(n_frames) if n_frames >= 8 else env
    global_spec = np.abs(np.fft.rfft(env_win, n=fft_size))
    fft_bpms = np.fft.rfftfreq(fft_size, d=hop_s) * 60.0
    g1 = np.interp(bpms, fft_bpms, global_spec, left=0.0, right=0.0)
    g2 = np.interp(bpms * 2.0, fft_bpms, global_spec, left=0.0, right=0.0)
    g4 = np.interp(bpms * 4.0, fft_bpms, global_spec, left=0.0, right=0.0)
    global_harmonic = g1 + 0.50 * g2 + 0.20 * g4

    # Windowed complex Fourier tempogram (Grosche & Müller, 2011) for PLP & tempo tracking.
    win_len = min(n_frames, max(32, round(win_s / hop_s)))
    step = max(1, round(frame_hop_s / hop_s))
    starts = list(range(0, max(1, n_frames - win_len + 1), step))
    if starts[-1] + win_len < n_frames:
        starts.append(max(0, n_frames - win_len))
    window = np.hanning(win_len)
    win_norm = max(float(window.sum()), 1e-9)

    frames = np.stack([env[s:s + win_len] * window for s in starts], axis=1)
    local_t = np.arange(win_len, dtype=np.float64) * hop_s
    kernel = np.exp(-2j * np.pi * freqs_hz[:, None] * local_t[None, :])
    fourier_local = (kernel @ frames) / win_norm
    start_t = np.asarray(starts, dtype=np.float64) * hop_s
    fourier_complex = fourier_local * np.exp(-2j * np.pi * freqs_hz[:, None] * start_t[None, :])
    fourier_mean = np.abs(fourier_complex).mean(axis=1)

    # Global biased autocorrelation tempogram (biased avoids amplifying noisy long lags).
    centered = np.maximum(0.0, env - np.mean(env) * 0.25)
    ac_fft_len = 1 << max(10, (2 * n_frames - 1).bit_length())
    spec = np.fft.rfft(centered, n=ac_fft_len)
    ac_full = np.fft.irfft(spec * np.conj(spec), n=ac_fft_len)[:n_frames]
    ac_biased = np.maximum(0.0, ac_full / max(float(ac_full[0]), 1e-12))

    lag_frames = (60.0 / bpms) / hop_s
    valid_lags = np.clip(lag_frames, 1.0, max(1.0, n_frames - 2.0))
    ac_curve = np.interp(valid_lags, np.arange(n_frames, dtype=np.float64), ac_biased)
    ac_curve = np.where(lag_frames <= 0.65 * n_frames, ac_curve, 0.0)

    g_norm = global_harmonic / max(float(global_harmonic.max()), 1e-9)
    f_norm = fourier_mean / max(float(fourier_mean.max()), 1e-9)
    a_norm = ac_curve / max(float(ac_curve.max()), 1e-9)
    # Hybrid tempogram combines sharp global spectral harmonic peaks with autocorrelation.
    spec_comb = 0.65 * g_norm + 0.35 * f_norm
    hybrid = np.sqrt(np.maximum(0.0, spec_comb * (0.25 + 0.75 * a_norm)))
    if hybrid.max() < 1e-6:
        hybrid = spec_comb
    weighted = hybrid * (0.75 + 0.25 * _tempo_prior(bpms))

    peaks, _ = find_peaks(weighted, distance=max(3, round(4.0 / 0.5)))
    if not len(peaks):
        peaks = np.array([int(np.argmax(weighted))])
    order = sorted(peaks, key=lambda idx: -float(weighted[idx]))[:8]
    candidates = [(round(float(bpms[i]), 3), float(weighted[i])) for i in order]

    return {
        "bpms": bpms,
        "fourier_complex": fourier_complex,
        "fourier_mean": fourier_mean,
        "global_harmonic": g_norm,
        "autocorr": ac_curve,
        "hybrid": hybrid,
        "weighted": weighted,
        "starts": np.asarray(starts, dtype=int),
        "win_len": win_len,
        "candidates": candidates,
    }


def compute_plp(
    tempogram: dict,
    n_frames: int,
    hop_s: float = HOP_S,
    bpm_range: tuple[float, float] | None = None,
) -> np.ndarray:
    """Compute Predominant Local Pulse (PLP) curve via overlap-add of optimal sinusoids."""
    bpms = tempogram["bpms"]
    f_comp = tempogram["fourier_complex"]
    starts = tempogram["starts"]
    win_len = tempogram["win_len"]
    window = np.hanning(win_len)

    if bpm_range is not None:
        lo, hi = bpm_range
        mask = np.flatnonzero((bpms >= lo) & (bpms <= hi))
        if not len(mask):
            mask = np.arange(len(bpms))
    else:
        mask = np.arange(len(bpms))

    mag = np.abs(f_comp[mask])
    plp = np.zeros(n_frames, dtype=np.float64)
    weight_sum = np.zeros(n_frames, dtype=np.float64)
    for col, s in enumerate(starts):
        local_idx = int(np.argmax(mag[:, col]))
        k = int(mask[local_idx])
        coeff = f_comp[k, col]
        amp = float(np.abs(coeff))
        if amp <= 1e-12:
            continue
        freq = float(bpms[k]) / 60.0
        phase = float(np.angle(coeff))
        end = min(n_frames, s + win_len)
        idx = np.arange(s, end, dtype=np.float64)
        w = window[:end - s]
        plp[s:end] += w * amp * np.cos(2.0 * np.pi * freq * (idx * hop_s) + phase)
        weight_sum[s:end] += w

    plp = np.where(weight_sum > 1e-9, plp / np.maximum(weight_sum, 1e-9), 0.0)
    plp = np.maximum(0.0, plp)
    return _robust_normalize(plp)


def _onset_peak_times(onset_env: np.ndarray, hop_s: float) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(peak_times_s, peak_heights)`` from the onset strength envelope."""
    pos = onset_env[onset_env > 0.02]
    thresh = max(0.10, float(np.percentile(pos, 50)) * 0.45) if pos.size else 0.10
    peaks, props = find_peaks(onset_env, height=thresh, distance=max(3, round(0.055 / hop_s)))
    if not len(peaks):
        return np.array([], dtype=np.float64), np.array([], dtype=np.float64)
    return peaks * hop_s, props["peak_heights"].astype(np.float64)


def _weighted_grid_misfit(peak_times: np.ndarray, peak_weights: np.ndarray, beat_times: np.ndarray) -> float:
    """Weighted RMS distance of audio onset peaks to nearest quarter/eighth/sixteenth grid point."""
    if len(peak_times) < 3 or len(beat_times) < 2:
        return 0.072
    pos = beat_at(peak_times, beat_times)
    err = pos - np.round(pos * 4.0) / 4.0
    w = np.maximum(peak_weights, 1e-6)
    return float(np.sqrt(np.sum(w * err * err) / np.sum(w)))


def _steady_phase_fit(curve: np.ndarray, period_frames: float) -> tuple[float, float]:
    """Return ``(best_phase_frames, mean_beat_strength)`` for a steady pulse."""
    n = len(curve)
    if period_frames < 4 or n < period_frames:
        return 0.0, 0.0
    n_steps = max(24, min(100, int(round(period_frames))))
    phases = np.linspace(0.0, period_frames, n_steps, endpoint=False)
    best_score, best_phase = -1.0, 0.0
    for ph in phases:
        pos = np.arange(ph, n, period_frames)
        idx = np.rint(pos).astype(int)
        idx = idx[(idx >= 0) & (idx < n)]
        if len(idx) < 2:
            continue
        score = float(curve[idx].mean())
        if score > best_score:
            best_score, best_phase = score, float(ph)
    return best_phase, max(0.0, best_score)


def _pulse_alternation(curve: np.ndarray, phase_frames: float, period_frames: float) -> float:
    """Ratio >= 1 between even and odd beats on ``curve``. High values indicate double-time."""
    pos = np.arange(phase_frames, len(curve), period_frames)
    idx = np.rint(pos).astype(int)
    idx = idx[(idx >= 0) & (idx < len(curve))]
    if len(idx) < 6:
        return 1.0
    vals = curve[idx]
    even, odd = float(vals[0::2].mean()), float(vals[1::2].mean())
    lo, hi = min(even, odd), max(even, odd)
    return hi / max(lo, 1e-6)


def _offbeat_ratio(curve: np.ndarray, phase_frames: float, period_frames: float) -> float:
    """Strength of midpoint (half-beat) relative to beat positions."""
    n = len(curve)
    on_idx = np.rint(np.arange(phase_frames, n, period_frames)).astype(int)
    off_idx = np.rint(np.arange(phase_frames + 0.5 * period_frames, n, period_frames)).astype(int)
    on_idx = on_idx[(on_idx >= 0) & (on_idx < n)]
    off_idx = off_idx[(off_idx >= 0) & (off_idx < n)]
    if len(on_idx) < 3 or len(off_idx) < 3:
        return 0.0
    return float(curve[off_idx].mean()) / max(float(curve[on_idx].mean()), 1e-6)


def disambiguate_tempo(
    tempogram: dict,
    onset_env: np.ndarray,
    energy_flux: np.ndarray,
    bass_onset_env: np.ndarray,
    hcdf: np.ndarray,
    hop_s: float = HOP_S,
) -> dict:
    """Evaluate multi-tempo candidates with grid misfit + half/double-time disambiguation."""
    bpms = tempogram["bpms"]
    hybrid = tempogram["hybrid"]
    g_harm = tempogram["global_harmonic"]
    h_norm = hybrid / max(float(hybrid.max()), 1e-9)

    smooth_onset = gaussian_filter1d(onset_env, sigma=max(1.0, 0.016 / hop_s))
    smooth_accent = gaussian_filter1d(
        0.45 * energy_flux + 0.25 * onset_env + 0.20 * bass_onset_env + 0.10 * hcdf,
        sigma=max(1.0, 0.020 / hop_s),
    )
    peak_t, peak_h = _onset_peak_times(onset_env, hop_s)
    iois = np.diff(peak_t)
    iois = iois[iois >= 0.05]
    median_ioi = float(np.median(iois)) if len(iois) else 0.5

    # Seed from top tempogram peaks plus their octave (0.5x, 2x) and 3:4/4:3 compound relatives.
    seed_bpms = [bpm for bpm, _ in tempogram["candidates"][:6]]
    pool = set()
    for b in seed_bpms:
        for mult in (0.5, 0.75, 1.0, 4.0 / 3.0, 2.0):
            cand = round(b * mult * 2.0) / 2.0
            if 55.0 <= cand <= 185.0:
                pool.add(cand)
    if not pool:
        pool.add(120.0)

    scored = []
    for cand in sorted(pool):
        near = (bpms >= cand - 1.5) & (bpms <= cand + 1.5)
        if not np.any(near):
            continue
        best_i = int(np.flatnonzero(near)[np.argmax(h_norm[near] + 0.35 * g_harm[near])])
        exact_bpm = float(bpms[best_i])
        period_s = 60.0 / exact_bpm
        period_f = period_s / hop_s
        phase_f, on_fit = _steady_phase_fit(smooth_onset, period_f)
        phase_s = phase_f * hop_s

        # Actual onset-peak grid tightness: rejects non-harmonic 3:2 / 2:3 traps!
        if len(peak_t) >= 4:
            pos = (peak_t - phase_s) / period_s
            err16 = float(np.sqrt(np.sum(peak_h * (pos - np.round(pos * 4.0) / 4.0) ** 2) / max(float(peak_h.sum()), 1e-9)))
            on16 = float(np.sum(peak_h[np.abs(pos - np.round(pos * 4.0) / 4.0) <= 0.10]) / max(float(peak_h.sum()), 1e-9))
        else:
            err16, on16 = 0.05, 0.5
        grid_score = max(0.0, 1.0 - err16 / 0.068)

        alt = _pulse_alternation(smooth_accent, phase_f, period_f)
        off_r = _offbeat_ratio(smooth_onset, phase_f, period_f)

        base = (
            0.34 * float(h_norm[best_i])
            + 0.16 * float(g_harm[best_i])
            + 0.30 * grid_score
            + 0.10 * on16
            + 0.10 * min(on_fit, 1.5) / 1.5
        )
        # Very gentle tactus prior (never lets a poor-fit 3:2 trap beat a crisp 72 or 140 BPM pulse).
        prior = 0.80 + 0.20 * float(_tempo_prior(np.array([exact_bpm]))[0])
        score = base * prior

        # Double-time penalty: fast pulse (>125 BPM) with strong even/odd alternation OR sparse attacks.
        if exact_bpm > 125.0 and (alt > 1.30 or median_ioi / period_s > 0.82):
            pen = 0.0
            if alt > 1.30:
                pen += 0.24 * min(alt - 1.30, 1.2)
            if median_ioi / period_s > 0.82:
                pen += 0.16 * min((median_ioi / period_s) - 0.82, 0.7)
            score *= max(0.55, 1.0 - pen)
        # Half-time penalty: slow pulse (<68 BPM) where half-beats are just as strong as beats.
        if exact_bpm < 68.0 and off_r > 0.82:
            score *= max(0.68, 1.0 - 0.30 * min(off_r - 0.82, 0.7))

        scored.append((score, exact_bpm, phase_s, err16))

    scored.sort(key=lambda item: -item[0])
    dedup = []
    for item in scored:
        if not any(abs(item[1] - prev[1]) < 3.0 for prev in dedup):
            dedup.append(item)

    if not dedup:
        return {
            "qpm": 120.0,
            "phase_guess_s": 0.0,
            "candidates": [(120.0, 0.0)],
            "confidence": 0.0,
        }

    top_score, top_bpm, top_phase_s, top_err16 = dedup[0]
    # Sub-0.5-BPM refinement using onset peaks if the signal is steady.
    if top_err16 < 0.042 and len(peak_t) >= 10:
        period_s = 60.0 / top_bpm
        pos = (peak_t - top_phase_s) / period_s
        q_pos = np.round(pos * 4.0) / 4.0
        inliers = np.abs(pos - q_pos) <= 0.11
        if np.sum(inliers) >= max(8, int(0.6 * len(peak_t))) and np.ptp(q_pos[inliers]) >= 4.0:
            slope, intercept = np.polyfit(q_pos[inliers], peak_t[inliers], 1, w=peak_h[inliers])
            if slope > 0:
                refined = 60.0 / slope
                if abs(refined - top_bpm) / top_bpm < 0.03:
                    top_bpm = float(refined)

    second_score = dedup[1][0] if len(dedup) > 1 else 0.0
    margin = (top_score - second_score) / max(top_score, 1e-9)
    grid_conf = float(np.clip(1.0 - top_err16 / 0.072, 0.10, 0.98))
    tempo_conf = float(np.clip(0.45 * grid_conf + 0.55 * min(1.0, 0.35 + margin * 3.0), 0.10, 0.99))
    if top_score < 0.15:
        tempo_conf = min(tempo_conf, 0.25)

    return {
        "qpm": round(top_bpm, 3),
        "phase_guess_s": float(top_phase_s),
        "candidates": [(round(bpm, 3), round(float(sc), 4)) for sc, bpm, _, _ in dedup[:5]],
        "confidence": round(tempo_conf, 4),
    }


def _dp_track_beats(activation: np.ndarray, period_frames: float, tightness: float = 120.0) -> np.ndarray | None:
    """Ellis (2007)-style dynamic programming beat tracker allowing ±35% tempo changes."""
    act = np.asarray(activation, dtype=np.float64)
    n = len(act)
    if n < max(12, int(2 * period_frames)):
        return None
    act = gaussian_filter1d(act, sigma=1.5)
    pos_vals = act[act > 0.02]
    if len(pos_vals):
        act = np.minimum(act / max(float(np.percentile(pos_vals, 75)), 1e-6), 1.6)

    ratios = np.exp(np.linspace(-0.35, 0.35, 41))
    lengths = np.unique(np.rint(period_frames * ratios).astype(int))
    lengths = lengths[lengths >= 15]
    if len(lengths) < 3:
        return None

    log_len = np.log(lengths.astype(np.float64))
    log_target = math.log(max(period_frames, 15.0))
    change = tightness * (log_len[:, None] - log_len[None, :]) ** 2
    anchor = 12.0 * (log_len - log_target) ** 2

    count = len(lengths)
    best = np.full((n, count), -np.inf, dtype=np.float64)
    origin = np.full((n, count), -1, dtype=np.int32)
    earliest = min(n - 1, int(round(1.5 * period_frames)))

    for t in range(n):
        val = act[t] - 0.30
        if t <= earliest:
            best[t] = val - anchor
        back = t - lengths
        valid = np.flatnonzero(back >= 0)
        if len(valid):
            half = 0.22 * act[t - lengths[valid] // 2]
            options = best[back[valid]] - change[valid]
            pick = options.argmax(axis=1)
            total = options[np.arange(len(valid)), pick] + val + half - 0.25 * anchor[valid]
            better = total > best[t, valid]
            best[t, valid[better]] = total[better]
            origin[t, valid[better]] = pick[better]

    tail = max(0, n - int(round(2.5 * period_frames)))
    flat_idx = int(np.argmax(best[tail:]))
    t, k = np.unravel_index(flat_idx, (n - tail, count))
    t = int(t) + tail
    k = int(k)
    path = [t]
    while origin[t, k] >= 0:
        prev_t = t - int(lengths[k])
        k = int(origin[t, k])
        t = prev_t
        path.append(t)
    frames = np.asarray(path[::-1], dtype=np.float64)
    if len(frames) < 4:
        return None
    return frames


def track_beats_audio(
    features: dict,
    tempogram: dict,
    qpm: float,
    tempo_mode: str = "auto",
) -> dict:
    """Track steady or expressive beats from audio onset strength + PLP + bass flux."""
    hop_s = features["hop_s"]
    onset_env = features["onset_env"]
    energy_flux = features["energy_flux"]
    bass_env = features["bass_onset_env"]
    n_frames = len(onset_env)
    duration_s = n_frames * hop_s

    plp = compute_plp(tempogram, n_frames, hop_s=hop_s, bpm_range=(qpm * 0.70, qpm * 1.40))
    activation = 0.42 * onset_env + 0.20 * energy_flux + 0.25 * plp + 0.13 * bass_env
    period_s = 60.0 / qpm
    period_f = period_s / hop_s

    smooth_act = gaussian_filter1d(activation, sigma=max(1.0, 0.018 / hop_s))
    phase_f, _ = _steady_phase_fit(smooth_act, period_f)
    phase_s = phase_f * hop_s
    steady_beats = np.arange(phase_s, duration_s + 0.5 * period_s, period_s, dtype=np.float64)
    if len(steady_beats) < 2:
        steady_beats = np.array([phase_s, phase_s + period_s], dtype=np.float64)

    peak_t, peak_h = _onset_peak_times(onset_env, hop_s)
    steady_misfit = _weighted_grid_misfit(peak_t, peak_h, steady_beats)

    beats = steady_beats
    followed = False
    tempo_var = 0.0
    if tempo_mode != "steady" and duration_s >= 4.0 * period_s:
        dp_frames = _dp_track_beats(activation, period_f)
        if dp_frames is not None and len(dp_frames) >= 4:
            dp_beats = dp_frames * hop_s
            on_w = float(np.sum(peak_h[np.abs((beat_at(peak_t, dp_beats) + 0.5) % 1.0 - 0.5) < 0.12])) if len(peak_t) else 0.0
            off_w = float(np.sum(peak_h[np.abs((beat_at(peak_t, dp_beats)) % 1.0 - 0.5) < 0.12])) if len(peak_t) else 0.0
            if off_w > on_w * 1.15:
                dp_beats = time_at(np.arange(-1, len(dp_beats)) + 0.5, dp_beats)
                dp_beats = dp_beats[(dp_beats >= 0.0) & (dp_beats <= duration_s + period_s)]
            if len(dp_beats) >= 4:
                for _ in range(2):
                    if len(peak_t) < 4:
                        break
                    where = beat_at(peak_t, dp_beats)
                    off = where - np.round(where * 4.0) / 4.0
                    idx = np.arange(len(dp_beats), dtype=np.float64)
                    near = np.exp(-0.5 * ((idx[:, None] - where[None, :]) / 0.8) ** 2) * peak_h[None, :] * (np.abs(off) < 0.12)
                    denom = near.sum(axis=1)
                    shift = (near @ off) / (denom + 1e-9 + 0.05 * max(float(denom.max()), 1e-9))
                    dp_beats = dp_beats + np.clip(shift, -0.08, 0.08) * np.gradient(dp_beats)
                if np.min(np.diff(dp_beats)) > 0.15:
                    dp_misfit = _weighted_grid_misfit(peak_t, peak_h, dp_beats)
                    ibis = np.diff(dp_beats)
                    tempo_var = float(np.std(ibis) / max(float(np.mean(ibis)), 1e-9))
                    if tempo_mode == "follow" or (
                        dp_misfit < 0.78 * steady_misfit and steady_misfit - dp_misfit > 0.01
                    ):
                        beats = dp_beats
                        followed = True
                        qpm = float(60.0 / np.mean(ibis))

    used_misfit = _weighted_grid_misfit(peak_t, peak_h, beats)
    beat_conf = float(np.clip(1.0 - used_misfit / 0.072, 0.05, 0.99))

    return {
        "beat_times": beats,
        "qpm": round(float(qpm), 3),
        "tempo_followed": followed,
        "tempo_variability": round(tempo_var, 4),
        "beat_misfit": round(used_misfit, 5),
        "beat_confidence": round(beat_conf, 4),
        "plp": plp,
    }


def _autocorr_lag(profile: np.ndarray, lag: int) -> float:
    """Normalized autocorrelation at ``lag`` beats, in [-1, 1]."""
    if len(profile) < lag + 4 or float(np.std(profile)) < 1e-9:
        return 0.0
    centered = profile - float(np.mean(profile))
    var = float(np.var(centered))
    if var < 1e-12:
        return 0.0
    return float((centered[lag:] @ centered[:-lag]) / ((len(centered) - lag) * var))


def _norm_vec(x: np.ndarray) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    if arr.size == 0:
        return arr
    span = float(np.max(arr) - np.min(arr))
    if span < 1e-9:
        return np.zeros_like(arr)
    return (arr - float(np.min(arr))) / span


def extract_accent_peaks(features: dict) -> tuple[list[float], list[float]]:
    """Extract compact audio onset peaks and their attack-only linear acoustic loudness strengths."""
    hop_s = features["hop_s"]
    onset = features["onset_env"]
    energy = features["energy_flux"]
    rms = features["rms_env"]
    peak_t, _ = _onset_peak_times(onset, hop_s)
    if not len(peak_t):
        return [], []
    n = len(energy)
    rad = max(2, round(0.030 / hop_s))
    strengths = []
    for t in peak_t:
        c = int(np.clip(round(t / hop_s), 0, n - 1))
        lo, hi = max(0, c - rad), min(n, c + rad + 1)
        pre_lo = max(0, c - rad * 2)
        rms_jump = max(0.0, float(np.max(rms[c:hi]) - np.min(rms[pre_lo:c + 1])))
        val = 0.80 * float(np.max(energy[lo:hi])) + 0.20 * rms_jump
        strengths.append(val)
    arr = np.asarray(strengths, dtype=np.float64)
    top = float(np.max(arr))
    if top > 1e-9:
        arr = arr / top
    return [round(float(t), 4) for t in peak_t], [round(float(v), 4) for v in arr]


def estimate_meter_and_downbeats(
    beat_times: np.ndarray,
    features: dict,
    meter: str | None = None,
    phase_s: float | None = None,
) -> dict:
    """Estimate meter (4/4, 3/4, 6/8, 2/4), downbeats, swing, and confidence scores from audio."""
    beats = np.asarray(beat_times, dtype=np.float64)
    hop_s = features["hop_s"]
    onset = features["onset_env"]
    energy = features["energy_flux"]
    rms = features["rms_env"]
    bass = features["bass_onset_env"]
    bass_ef = features["bass_energy_flux"]
    high = features["high_onset_env"]
    bass_e = features["bass_energy"]
    hcdf = features["hcdf"]
    chroma = features["chroma"]
    n_frames = len(onset)
    k_beats = len(beats)

    if k_beats < 3:
        fallback_meter = meter or "4/4"
        first = float(phase_s if phase_s is not None else (beats[0] if k_beats else 0.0))
        return {
            "meter": fallback_meter,
            "phase_s": first,
            "downbeat_index": 0,
            "downbeat_times": [first],
            "meter_scores": {"4/4": 0.5, "3/4": 0.0, "6/8": 0.0, "2/4": 0.0},
            "meter_confidence": 0.15,
            "downbeat_confidence": 0.15,
            "downbeat_phase_scores": {},
            "swing": {"ratio": 0.5, "detected": False, "confidence": 0.0},
            "is_compound": fallback_meter == "6/8",
            "beat_times_adjusted": beats,
        }

    # Beat-synchronous feature extraction combining linear dynamic accents, bass and harmony.
    b_dyn = np.zeros(k_beats, dtype=np.float64)
    b_onset = np.zeros(k_beats, dtype=np.float64)
    b_bass = np.zeros(k_beats, dtype=np.float64)
    b_hcdf = np.zeros(k_beats, dtype=np.float64)
    b_chroma = np.zeros((12, k_beats), dtype=np.float64)
    rad_on = max(2, round(0.045 / hop_s))
    rad_hcdf = max(3, round(0.080 / hop_s))

    for i, t in enumerate(beats):
        c = int(np.clip(round(t / hop_s), 0, n_frames - 1))
        lo_o, hi_o = max(0, c - rad_on), min(n_frames, c + rad_on + 1)
        lo_h, hi_h = max(0, c - rad_hcdf), min(n_frames, c + rad_hcdf + 1)
        b_onset[i] = float(np.max(onset[lo_o:hi_o]))
        b_dyn[i] = 0.65 * float(np.max(energy[lo_o:hi_o])) + 0.35 * float(np.max(rms[lo_o:hi_o]))
        pre_lo = max(0, c - rad_on * 2)
        post_hi = min(n_frames, c + rad_on * 2 + 1)
        bass_jump = max(0.0, float(np.mean(bass_e[c:post_hi]) - np.mean(bass_e[pre_lo:max(pre_lo + 1, c)])))
        b_bass[i] = 0.55 * float(np.max(bass_ef[lo_o:hi_o])) + 0.30 * float(np.max(bass[lo_o:hi_o])) + 0.15 * bass_jump
        b_hcdf[i] = float(np.max(hcdf[lo_h:hi_h]))

        nxt = int(np.clip(round((beats[i + 1] if i + 1 < k_beats else t + (beats[-1] - beats[-2])) / hop_s), c + 1, n_frames))
        seg = chroma[:, c:nxt]
        if seg.shape[1] > 0:
            mean_c = seg.mean(axis=1)
            norm_c = float(np.linalg.norm(mean_c))
            b_chroma[:, i] = mean_c / max(norm_c, 1e-8)

    b_hchange = np.zeros(k_beats, dtype=np.float64)
    if k_beats > 1:
        cos_prev = np.sum(b_chroma[:, 1:] * b_chroma[:, :-1], axis=0)
        b_hchange[1:] = np.clip(1.0 - cos_prev, 0.0, 1.0)
        b_hchange[0] = float(np.mean(b_hchange[1:]))

    # Weight linear dynamic attack energy strongly (captures acoustic downbeat accents!).
    b_accent = (
        0.40 * _norm_vec(b_dyn)
        + 0.25 * _norm_vec(b_bass)
        + 0.20 * _norm_vec(b_hcdf)
        + 0.15 * _norm_vec(b_hchange)
    )

    frame_times = features["times"]
    valid_mask = (frame_times >= beats[0]) & (frame_times < beats[-1])
    phase_hist = np.zeros(24, dtype=np.float64)
    phase_counts = np.zeros(24, dtype=np.float64)
    if np.any(valid_mask):
        b_pos = beat_at(frame_times[valid_mask], beats)
        sub_bin = np.floor((b_pos % 1.0) * 24.0).astype(int) % 24
        sub_env = 0.7 * onset[valid_mask] + 0.3 * high[valid_mask]
        np.add.at(phase_hist, sub_bin, sub_env)
        np.add.at(phase_counts, sub_bin, 1.0)
        phase_hist = np.where(phase_counts > 0, phase_hist / np.maximum(phase_counts, 1.0), 0.0)

    binary_e = float(np.mean(phase_hist[[11, 12, 13]]))
    ternary_e = float(0.5 * (np.mean(phase_hist[[7, 8, 9]]) + np.mean(phase_hist[[15, 16, 17]])))
    offbeat_total = float(np.sum(phase_hist[4:20]))

    def chroma_repeat(lag: int) -> float:
        if k_beats <= lag + 2:
            return 0.0
        return float(np.mean(np.sum(b_chroma[:, lag:] * b_chroma[:, :-lag], axis=0)))

    def phase_contrast(bar_len: int) -> tuple[float, int, np.ndarray]:
        scores = np.array([
            float(b_accent[p::bar_len].mean()) if len(b_accent) > p else 0.0
            for p in range(bar_len)
        ], dtype=np.float64)
        best_p = int(np.argmax(scores))
        if bar_len < 2 or float(np.max(scores)) < 1e-9:
            return 0.0, 0, scores
        others = np.delete(scores, best_p)
        contrast = float((scores[best_p] - np.mean(others)) / max(float(np.std(b_accent)), 0.15))
        return max(0.0, contrast), best_p, scores

    lag_scores = {}
    phase_info = {}
    for L in (2, 3, 4):
        ac = max(0.0, _autocorr_lag(b_accent, L))
        cs = chroma_repeat(L)
        con, best_p, p_scores = phase_contrast(L)
        lag_scores[L] = 0.45 * ac + 0.35 * min(con, 2.0) / 2.0 + 0.20 * max(0.0, cs)
        phase_info[L] = (best_p, p_scores)

    # Check bar-midpoint accent at 1.5 quarters (compound duple 6/8 at quarter-note beat level).
    mid_68_ratio = 0.0
    if k_beats >= 6:
        best_p3 = phase_info[3][0]
        if best_p3 + 3 < k_beats:
            mid_vals, beat23_vals = [], []
            for idx_b in range(best_p3, k_beats - 2, 3):
                t1, t2 = beats[idx_b + 1], beats[idx_b + 2]
                t_mid = 0.5 * (t1 + t2)
                c_mid = int(np.clip(round(t_mid / hop_s), 0, n_frames - 1))
                lo_m, hi_m = max(0, c_mid - rad_on), min(n_frames, c_mid + rad_on + 1)
                mid_vals.append(float(np.max(energy[lo_m:hi_m])) + 0.4 * float(np.max(onset[lo_m:hi_m])))
                beat23_vals.append(0.5 * (b_dyn[idx_b + 1] + b_dyn[idx_b + 2] + 0.4 * (b_onset[idx_b + 1] + b_onset[idx_b + 2])))
            if mid_vals and beat23_vals:
                mid_68_ratio = float(np.mean(mid_vals)) / max(float(np.mean(beat23_vals)), 1e-6)

    compound_dotted_pulse = (
        offbeat_total > 1e-6
        and ternary_e > binary_e * 1.35
        and lag_scores[2] >= lag_scores[3] - 0.05
    )

    score_44 = lag_scores[4] + 0.12 * max(0.0, _autocorr_lag(b_accent, 2))
    score_34 = lag_scores[3]
    score_68 = lag_scores[3] * (1.22 if mid_68_ratio > 1.12 else 0.72)
    if compound_dotted_pulse:
        score_68 = max(score_68, lag_scores[2] * 1.12)
    p4_scores = phase_info[4][1]
    b13_sim = 0.0
    if len(p4_scores) == 4 and float(np.max(p4_scores)) > 1e-9:
        p4_best = phase_info[4][0]
        b1, b3 = p4_scores[p4_best], p4_scores[(p4_best + 2) % 4]
        b13_sim = min(b1, b3) / max(b1, b3, 1e-9)
    score_24 = lag_scores[2] * (0.95 if (b13_sim > 0.90 and _autocorr_lag(b_accent, 2) > _autocorr_lag(b_accent, 4) + 0.15) else 0.70)

    meter_scores = {
        "4/4": round(float(score_44), 4),
        "3/4": round(float(score_34), 4),
        "6/8": round(float(score_68), 4),
        "2/4": round(float(score_24), 4),
    }

    if meter is not None:
        chosen_meter = meter
        meter_conf = 1.0
    else:
        ranked_m = sorted(meter_scores.items(), key=lambda kv: -kv[1])
        chosen_meter = ranked_m[0][0]
        if ranked_m[0][1] < 0.05:
            chosen_meter = "4/4"
            meter_conf = 0.2
        else:
            margin_m = (ranked_m[0][1] - ranked_m[1][1]) / max(ranked_m[0][1], 1e-6)
            meter_conf = float(np.clip(0.30 + 0.70 * min(1.0, margin_m * 3.0), 0.15, 0.98))

    beats_out = beats
    if chosen_meter == "6/8" and compound_dotted_pulse and mid_68_ratio <= 1.12:
        q_positions = np.arange(0.0, (k_beats - 1) * 1.5 + 1e-6, 1.0) / 1.5
        beats_out = time_at(q_positions, beats)

    bar_beats = {"2/4": 2, "4/4": 4}.get(chosen_meter, 3)
    best_p, p_scores = phase_info.get(bar_beats, (0, np.zeros(bar_beats)))
    if phase_s is not None:
        down_idx = int(np.clip(round(float(beat_at(phase_s, beats_out))), 0, len(beats_out) - 1))
        down_phase_s = float(phase_s)
        down_conf = 1.0
    else:
        if beats_out is not beats:
            best_p = (phase_info[2][0] * 3) // 2 % bar_beats
            down_conf = 0.65
        else:
            order_p = np.argsort(p_scores)[::-1]
            top_p = float(p_scores[order_p[0]]) if len(order_p) else 0.0
            sec_p = float(p_scores[order_p[1]]) if len(order_p) > 1 else 0.0
            if k_beats < 2 * bar_beats or top_p < 1.08 * max(float(p_scores[0]), 1e-9):
                best_p = 0
                down_conf = 0.35 if k_beats >= bar_beats else 0.20
            else:
                margin_p = (top_p - sec_p) / max(top_p, 1e-9)
                down_conf = float(np.clip(0.35 + 0.65 * min(1.0, margin_p * 3.0), 0.20, 0.98))
        down_idx = int(best_p)
        down_phase_s = float(beats_out[down_idx]) if down_idx < len(beats_out) else float(beats_out[0])

    downbeat_times = [float(t) for t in beats_out[down_idx % bar_beats::bar_beats]]

    # Swing recognition on simple meters: locate offbeat peak in phase [0.42, 0.75].
    swing_ratio = 0.50
    swing_detected = False
    swing_conf = 0.0
    if chosen_meter != "6/8" and offbeat_total > 1e-6:
        sub_slice = phase_hist[10:19]
        sub_phases = (np.arange(10, 19, dtype=np.float64) + 0.5) / 24.0
        if float(sub_slice.sum()) > 1e-6:
            peak_bin = int(np.argmax(sub_slice))
            lo_s, hi_s = max(0, peak_bin - 1), min(len(sub_slice), peak_bin + 2)
            w_slice = sub_slice[lo_s:hi_s]
            swing_ratio = float(np.sum(w_slice * sub_phases[lo_s:hi_s]) / max(float(w_slice.sum()), 1e-9))
            straight_e = float(np.mean(phase_hist[11:14]))
            swung_e = float(np.mean(phase_hist[14:18]))
            if 0.58 <= swing_ratio <= 0.73 and swung_e > straight_e * 1.35:
                swing_detected = True
                swing_conf = float(np.clip((swung_e / max(straight_e, 1e-6) - 1.2) / 1.5, 0.25, 0.95))

    return {
        "meter": chosen_meter,
        "phase_s": round(down_phase_s, 5),
        "downbeat_index": down_idx,
        "downbeat_times": downbeat_times,
        "meter_scores": meter_scores,
        "meter_confidence": round(meter_conf, 4),
        "downbeat_confidence": round(down_conf, 4),
        "downbeat_phase_scores": {
            str(L): [round(float(v), 4) for v in phase_info[L][1]] for L in (2, 3, 4)
        },
        "swing": {
            "ratio": round(swing_ratio, 4),
            "detected": swing_detected,
            "confidence": round(swing_conf, 4),
        },
        "is_compound": chosen_meter == "6/8",
        "beat_times_adjusted": beats_out,
    }


def _analyze_with_beat_this(path: Path, start_s: float = 0.0, end_s: float | None = None) -> dict:
    """Optional neural beat & downbeat tracker backend using `beat_this` (MIT, ISMIR 2024)."""
    try:
        from beat_this.inference import Audio2Beats
    except ImportError as exc:
        raise ImportError(
            "Optional neural beat tracker 'beat_this' is not installed. "
            "Use --beat-tracker dsp (or auto) or install beat_this in your environment."
        ) from exc

    mono, sr = read_mono(path, start_s=start_s, end_s=end_s)
    tracker = Audio2Beats(checkpoint_path="final0", device="cpu", dbn=False)
    beats, downbeats = tracker(mono, sr)
    beats = np.asarray(beats, dtype=np.float64)
    downbeats = np.asarray(downbeats, dtype=np.float64)
    if len(beats) < 2:
        raise ValueError("beat_this detected fewer than two beats")
    ibis = np.diff(beats)
    qpm = float(60.0 / np.median(ibis))
    tempo_var = float(np.std(ibis) / max(float(np.mean(ibis)), 1e-9))
    meter = "4/4"
    if len(downbeats) >= 2:
        counts = []
        for a, b in zip(downbeats, downbeats[1:]):
            n_in = int(np.sum((beats >= a - 0.05) & (beats < b - 0.05)))
            if 2 <= n_in <= 6:
                counts.append(n_in)
        if counts:
            common = int(round(float(np.median(counts))))
            meter = {2: "2/4", 3: "3/4", 4: "4/4", 6: "6/8"}.get(common, "4/4")
    phase_s = float(downbeats[0]) if len(downbeats) else float(beats[0])
    return {
        "source": "audio",
        "backend": "beat-this",
        "audio_sha256": _file_sha256(path),
        "duration_s": round(len(mono) / sr, 4),
        "qpm": round(qpm, 3),
        "phase_s": round(phase_s, 5),
        "meter": meter,
        "beat_times": [round(float(t), 5) for t in beats],
        "downbeat_times": [round(float(t), 5) for t in downbeats],
        "tempo_candidates": [round(qpm, 3)],
        "tempo_followed": tempo_var > 0.03,
        "tempo_variability": round(tempo_var, 4),
        "meter_scores": {meter: 1.0},
        "downbeat_phase_scores": {},
        "accent_times_s": [],
        "accent_strengths": [],
        "swing": {"ratio": 0.5, "detected": False, "confidence": 0.0},
        "confidence": {
            "tempo": 0.9,
            "meter": 0.85 if len(downbeats) >= 2 else 0.4,
            "downbeat": 0.85 if len(downbeats) else 0.3,
            "beat": 0.9,
            "overall": 0.85 if len(downbeats) >= 2 else 0.55,
        },
    }


def analyze_audio(
    path: Path | str,
    start_s: float = 0.0,
    end_s: float | None = None,
    qpm: float | None = None,
    phase_s: float | None = None,
    meter: str | None = None,
    tempo: str = "auto",
    backend: str = "dsp",
) -> dict:
    """Run full audio-based rhythmic analysis and return a JSON-serializable summary dict."""
    path = Path(path)
    if backend == "beat-this":
        return _analyze_with_beat_this(path, start_s=start_s, end_s=end_s)
    if backend not in ("dsp", "auto"):
        raise ValueError(f"Unknown audio beat tracker backend: {backend!r}")

    mono, sr = read_mono(path, start_s=start_s, end_s=end_s)
    duration_s = len(mono) / sr
    if duration_s < MIN_DURATION_S:
        raise ValueError(f"Audio excerpt ({duration_s:.2f} s) is too short for audio rhythm analysis")

    features = extract_features(mono, sr)
    tempogram = compute_tempogram(features["onset_env"], hop_s=features["hop_s"])

    if qpm is not None:
        chosen_qpm = float(qpm)
        tempo_conf = 1.0
        candidates = [round(chosen_qpm, 3)] + [
            round(b, 3) for b, _ in tempogram["candidates"][:4] if abs(b - chosen_qpm) > 2.0
        ]
    else:
        disamb = disambiguate_tempo(
            tempogram, features["onset_env"], features["energy_flux"],
            features["bass_onset_env"], features["hcdf"], hop_s=features["hop_s"],
        )
        chosen_qpm = disamb["qpm"]
        tempo_conf = disamb["confidence"]
        candidates = [b for b, _ in disamb["candidates"]]

    tracked = track_beats_audio(features, tempogram, chosen_qpm, tempo_mode=tempo)
    metrical = estimate_meter_and_downbeats(
        tracked["beat_times"], features, meter=meter, phase_s=phase_s,
    )
    accent_times, accent_strengths = extract_accent_peaks(features)
    beats_final = metrical["beat_times_adjusted"]
    final_qpm = tracked["qpm"]
    if beats_final is not tracked["beat_times"] and len(beats_final) >= 2:
        final_qpm = float(60.0 / np.mean(np.diff(beats_final)))

    overall_conf = round(float(
        0.35 * tempo_conf
        + 0.25 * tracked["beat_confidence"]
        + 0.20 * metrical["meter_confidence"]
        + 0.20 * metrical["downbeat_confidence"]
    ), 4)

    return {
        "source": "audio",
        "backend": "dsp",
        "audio_sha256": _file_sha256(path),
        "duration_s": round(duration_s, 4),
        "qpm": round(float(final_qpm), 3),
        "phase_s": metrical["phase_s"],
        "meter": metrical["meter"],
        "beat_times": [round(float(t), 5) for t in beats_final],
        "downbeat_times": [round(float(t), 5) for t in metrical["downbeat_times"]],
        "tempo_candidates": candidates[:5],
        "tempo_followed": tracked["tempo_followed"],
        "tempo_variability": tracked["tempo_variability"],
        "beat_misfit": tracked["beat_misfit"],
        "meter_scores": metrical["meter_scores"],
        "downbeat_phase_scores": metrical["downbeat_phase_scores"],
        "accent_times_s": accent_times,
        "accent_strengths": accent_strengths,
        "swing": metrical["swing"],
        "confidence": {
            "tempo": round(float(tempo_conf), 4),
            "beat": tracked["beat_confidence"],
            "meter": metrical["meter_confidence"],
            "downbeat": metrical["downbeat_confidence"],
            "overall": overall_conf,
        },
    }
