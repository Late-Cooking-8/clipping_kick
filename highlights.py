"""
Finds "interesting" moments in a stream VOD without needing chat data.

Original version used raw audio loudness (RMS) alone. That over-picks any
sustained loud talking. This version scores each moment on a blend of free,
librosa-only signals:

  * energy       — RMS loudness (hype, shouting, laughter, reactions)
  * transients   — onset strength (bursts of activity: hits, cuts, sudden
                   reactions) rather than just "someone is talking loudly"
  * dynamics     — how much louder the moment is than its ~30s surroundings,
                   so a genuine spike beats a flat loud stretch

A moment that is loud AND spiky AND stands out from its neighbourhood scores
highest. Still a shortlist generator — you review the clips before posting —
but a noticeably better one than loudness alone.
"""

from __future__ import annotations

import numpy as np
import librosa


def _normalize(x: np.ndarray) -> np.ndarray:
    lo = float(np.min(x))
    rng = float(np.max(x) - lo)
    if rng < 1e-9:
        return np.zeros_like(x)
    return (x - lo) / rng


def _smooth(x: np.ndarray, window: int) -> np.ndarray:
    if window <= 1:
        return x
    kernel = np.ones(window) / window
    return np.convolve(x, kernel, mode="same")


def find_highlight_windows(
    audio_path,
    num_windows: int = 10,
    window_seconds: int = 40,
    min_gap_seconds: int = 60,
    return_scores: bool = False,
):
    """
    Returns a sorted list of clip START times (seconds), one per highlight,
    spaced at least `min_gap_seconds` apart. If `return_scores` is True,
    returns a list of (start, score) tuples instead (unsorted-by-time,
    highest score first) — used by callers that want to rank/limit further.
    """
    y, sr = librosa.load(str(audio_path), sr=22050, mono=True)

    hop_length = 512
    frame_length = 2048

    rms = librosa.feature.rms(y=y, frame_length=frame_length, hop_length=hop_length)[0]
    onset = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop_length)

    n = min(len(rms), len(onset))
    rms, onset = rms[:n], onset[:n]
    times = librosa.frames_to_time(np.arange(n), sr=sr, hop_length=hop_length)

    # ~2s smoothing so a single mic pop doesn't beat a sustained moment.
    frames_per_sec = sr / hop_length
    smooth_win = max(1, int(frames_per_sec * 2))
    rms_s = _smooth(_normalize(rms), smooth_win)
    onset_s = _smooth(_normalize(onset), smooth_win)

    # "dynamics": how far above the local ~30s average this moment sits.
    local_win = max(1, int(frames_per_sec * 30))
    local_avg = _smooth(rms, local_win)
    dynamics = _normalize(np.maximum(0.0, rms - local_avg))
    dynamics_s = _smooth(dynamics, smooth_win)

    score = 0.5 * rms_s + 0.3 * onset_s + 0.2 * dynamics_s

    order = np.argsort(score)[::-1]

    chosen: list[tuple[float, float]] = []
    for idx in order:
        t = float(times[idx])
        if all(abs(t - c) >= min_gap_seconds for c, _ in chosen):
            chosen.append((t, float(score[idx])))
        if len(chosen) >= num_windows:
            break

    # Start each clip a bit before its peak so the build-up is included.
    lead_in = window_seconds * 0.3
    adjusted = [(max(0.0, t - lead_in), s) for t, s in chosen]

    if return_scores:
        adjusted.sort(key=lambda x: x[1], reverse=True)
        return adjusted

    starts = sorted(t for t, _ in adjusted)
    return starts
