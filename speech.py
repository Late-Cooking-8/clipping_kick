"""
Shared speech/transcription helpers built on the vendored faster-whisper
tiny model. Two jobs:

  1. Give the laughter detector its transcripts (see laughter_detect.py).
  2. Snap clip start/end times to speech pauses so clips stop beginning and
     ending in the middle of a word — the "half word" problem.

Model note: the tiny Whisper model is vendored under whisper-model/ and
loaded from disk, never Hugging Face Hub, because CI/VPS runners can't
always reach the Hub mid-run. One shared instance is reused across all
calls (loading it is the expensive part).
"""

from __future__ import annotations

from pathlib import Path

_MODEL_DIR = Path(__file__).resolve().parent / "whisper-model"
_model = None


def get_model():
    global _model
    if _model is None:
        from faster_whisper import WhisperModel

        _model = WhisperModel(str(_MODEL_DIR), device="cpu", compute_type="int8")
    return _model


def transcribe_text(
    audio_path: Path, start_seconds: float, duration_seconds: float, language: str = "mk"
) -> str:
    """Plain transcript text for the window [start, start+duration]."""
    model = get_model()
    end_seconds = start_seconds + duration_seconds
    segments, _ = model.transcribe(
        str(audio_path),
        language=language,
        clip_timestamps=[start_seconds, end_seconds],
        vad_filter=True,
    )
    return " ".join(seg.text for seg in segments)


def transcribe_words(
    audio_path: Path,
    start_seconds: float,
    duration_seconds: float,
    language: str = "mk",
) -> list[tuple[float, float, str]]:
    """
    Returns a list of (word_start, word_end, text) in ABSOLUTE seconds for
    the window [start, start+duration]. Empty list if nothing was spoken
    (silence) or transcription failed.
    """
    model = get_model()
    end_seconds = start_seconds + duration_seconds
    try:
        segments, _ = model.transcribe(
            str(audio_path),
            language=language,
            clip_timestamps=[max(0.0, start_seconds), end_seconds],
            vad_filter=True,
            word_timestamps=True,
        )
    except Exception:
        return []

    words: list[tuple[float, float, str]] = []
    for seg in segments:
        for w in getattr(seg, "words", None) or []:
            if w.start is None or w.end is None:
                continue
            words.append((float(w.start), float(w.end), w.word))
    return words


def snap_start(
    audio_path: Path,
    desired_start: float,
    search: float = 3.0,
    min_gap: float = 0.25,
    language: str = "mk",
) -> float:
    """
    Nudge a clip's START to a clean word boundary near `desired_start` so it
    doesn't open mid-word. We look at words within +/- `search` seconds and
    snap to the beginning of a word that is preceded by a real pause
    (>= min_gap of silence), choosing the one closest to the original time.
    Falls back to the original time if there's nothing to snap to.
    """
    words = transcribe_words(
        audio_path, max(0.0, desired_start - search), search * 2, language
    )
    if not words:
        return max(0.0, desired_start)

    window_floor = max(0.0, desired_start - search)
    prev_end = window_floor
    gapped: list[float] = []   # word-starts preceded by a real silence
    all_starts: list[float] = []
    for w_start, w_end, _ in words:
        if (w_start - prev_end) >= min_gap:
            gapped.append(w_start)
        all_starts.append(w_start)
        prev_end = w_end

    pool = gapped or all_starts
    snap = min(pool, key=lambda t: abs(t - desired_start))
    return max(0.0, snap)


def snap_end(
    audio_path: Path,
    desired_end: float,
    search: float = 3.0,
    min_gap: float = 0.25,
    language: str = "mk",
) -> float:
    """
    Nudge a clip's END to a clean word boundary near `desired_end` so it
    doesn't cut off mid-word. Snaps to the END of a word that is followed by
    a pause (>= min_gap), closest to the original time.
    """
    words = transcribe_words(
        audio_path, max(0.0, desired_end - search), search * 2, language
    )
    if not words:
        return desired_end

    gapped: list[float] = []   # word-ends followed by a real silence
    all_ends: list[float] = []
    for i, (w_start, w_end, _) in enumerate(words):
        next_start = words[i + 1][0] if i + 1 < len(words) else None
        if next_start is None or (next_start - w_end) >= min_gap:
            gapped.append(w_end)
        all_ends.append(w_end)

    pool = gapped or all_ends
    return min(pool, key=lambda t: abs(t - desired_end))


def snap_window(
    audio_path: Path,
    start: float,
    clip_seconds: float,
    language: str = "mk",
    max_stretch: float = 0.4,
) -> tuple[float, float]:
    """
    Returns (snapped_start, snapped_duration) for a clip that originally ran
    [start, start+clip_seconds]. Both ends snap to speech pauses, and the
    resulting duration is clamped to within +/- max_stretch of the target so
    a bad transcription can never produce a 2-second or 90-second clip.
    """
    desired_end = start + clip_seconds
    s = snap_start(audio_path, start, language=language)
    e = snap_end(audio_path, desired_end, language=language)

    lo = clip_seconds * (1 - max_stretch)
    hi = clip_seconds * (1 + max_stretch)
    duration = e - s
    if duration < lo or duration > hi:
        # Snapping drifted too far — keep the clean start, use target length.
        duration = clip_seconds
    return max(0.0, s), float(duration)
