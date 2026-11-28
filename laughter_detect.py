"""
Finds "funny"/reaction moments using speech transcription — a different
signal than pure audio energy. Energy alone catches loud moments (which
includes laughing, but also just loud talking/yelling); this scans a
wider set of candidate windows with Whisper and flags ones where the
transcript actually contains laughter patterns ("хахаха", "hahaha", etc.).

Transcription (the vendored tiny model, loaded once) now lives in speech.py
and is shared with the clip-boundary snapper, so there's a single model
instance for the whole run.
"""

from __future__ import annotations

import re
from pathlib import Path

from speech import transcribe_text

LAUGH_PATTERN = re.compile(
    r"(ха){2,}|(ha){2,}|hahaha|xaxaxa|(хи){2,}|(he){2,}",
    re.IGNORECASE,
)


def find_laughter_windows(
    audio_path: Path,
    candidate_starts: list[float],
    window_seconds: int,
    exclude_starts: list[float] | None = None,
    max_results: int = 2,
    language: str = "mk",
) -> list[float]:
    """
    Scans candidate_starts (a wider list than the main highlight picks)
    and returns up to max_results start times whose transcripts contain
    laughter patterns, ranked by match count. Skips any candidate too
    close to an already-chosen window (exclude_starts) so these are
    genuinely NEW moments, not duplicates of the main clips.
    """
    exclude_starts = exclude_starts or []
    scored: list[tuple[int, float]] = []

    for start in candidate_starts:
        if any(abs(start - e) < window_seconds for e in exclude_starts):
            continue
        try:
            text = transcribe_text(audio_path, start, window_seconds, language)
        except Exception:
            continue
        matches = len(LAUGH_PATTERN.findall(text))
        if matches > 0:
            scored.append((matches, start))

    scored.sort(key=lambda t: t[0], reverse=True)
    return [start for _, start in scored[:max_results]]
