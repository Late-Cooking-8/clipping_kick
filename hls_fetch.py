"""
Fetches EXACT clip windows directly from Kick's HLS source at the highest
available quality — used AFTER highlight detection has already picked the
10 timestamps from the cheap 480p analysis copy.

Why this exists instead of just cutting from the 480p file: the low-res
download is for *finding* moments cheaply; this module re-fetches just
those few specific windows at full quality (often 1080p60) for the actual
output clips.

Why not yt-dlp --download-sections for this: confirmed bug (see main.py's
get_latest_vod docstring) where that flag can fetch far more than
requested against long Kick HLS streams — it's what filled a GitHub
Actions runner's entire disk once already. This module instead parses
the HLS playlist directly and only ever requests the handful of segments
that actually overlap each requested window, so the data pulled is
bounded by the clip length, not the stream length, regardless of which
tool is used.

Verified live against Kick on 2026-09-03: the channel API's "source"
field is a working master.m3u8 URL, still fetchable hours after a stream
ends, listing multiple quality variants (e.g. 1080p60 at ~8 Mbps) each
with a normal HLS media playlist of ~12.5s segments.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import m3u8
import requests


def _variant_height(p) -> int:
    res = p.stream_info.resolution if p.stream_info else None
    return res[1] if res else 0


def get_variant_url(master_url: str, max_height: int | None = None) -> str:
    """Absolute URL of a variant's media playlist from the master.

    max_height=None -> the highest-resolution variant (for output clips).
    max_height=N    -> the highest variant with height <= N (e.g. 480 for a
                       fallback, or ~200 to grab the smallest for cheap audio
                       analysis). Falls back to the lowest variant if none
                       qualify. Returns master_url unchanged if it isn't a
                       master playlist (some sources hand back a media list).
    """
    playlist = m3u8.load(master_url)
    if not playlist.playlists:
        return master_url
    variants = sorted(playlist.playlists, key=_variant_height)  # ascending
    if max_height is None:
        return variants[-1].absolute_uri
    eligible = [p for p in variants if _variant_height(p) <= max_height]
    chosen = eligible[-1] if eligible else variants[0]
    return chosen.absolute_uri


def get_highest_quality_variant_url(master_url: str) -> str:
    """Back-compat alias: the highest-resolution variant's media playlist."""
    return get_variant_url(master_url, None)


def fetch_high_quality_window(
    master_url: str,
    start_seconds: float,
    duration_seconds: int,
    concat_out_path: Path,
    max_height: int | None = None,
) -> float:
    """
    Downloads only the HLS segments overlapping [start, start+duration]
    from the chosen variant (highest by default; pass max_height to cap it,
    e.g. 480 for a lighter fallback), concatenates them (raw .ts, no
    re-encoding) into concat_out_path, and returns the trim OFFSET in
    seconds into that concatenated file where the requested window
    actually begins (segment boundaries rarely land exactly on the
    requested start time). Pass that offset to cut_and_reframe_clip.
    """
    variant_url = get_variant_url(master_url, max_height)
    media = m3u8.load(variant_url)

    end_seconds = start_seconds + duration_seconds
    cumulative = 0.0
    needed_urls: list[str] = []
    window_start_offset: float | None = None

    for segment in media.segments:
        seg_start = cumulative
        seg_end = cumulative + segment.duration
        if seg_end > start_seconds and seg_start < end_seconds:
            if window_start_offset is None:
                window_start_offset = seg_start
            needed_urls.append(segment.absolute_uri)
        cumulative = seg_end
        if seg_start >= end_seconds:
            break

    if not needed_urls:
        raise RuntimeError(
            f"No HLS segments found for window {start_seconds}-{end_seconds}s "
            f"(playlist covers 0-{cumulative:.1f}s)"
        )

    concat_out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(concat_out_path, "wb") as out_f:
        for seg_url in needed_urls:
            resp = requests.get(seg_url, timeout=30)
            resp.raise_for_status()
            out_f.write(resp.content)

    return start_seconds - window_start_offset
