"""
Central configuration loader.

Supports two modes, old and new, so nothing that already worked breaks:

  * NEW (recommended): a `streamers.json` file lists one or more channels,
    each with optional per-streamer overrides. This is what makes the
    "run 5 streamers at once" goal possible.

  * OLD (back-compat): if there's no streamers.json (or it has no
    `streamers` list), we fall back to the single `KICK_CHANNEL` env var,
    exactly like the original single-streamer setup.

Secrets (TikTok client key/secret, rclone config) never live here — they
stay in the environment / .env / rclone.conf. This file only decides
*what to clip and how*, not *credentials*.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent
CONFIG_FILE = Path(os.getenv("STREAMERS_CONFIG", str(ROOT / "streamers.json")))

# Global paths / infra (shared by all streamers). Still env-driven so the
# VPS deploy and local runs can point them wherever.
WORK_DIR = Path(os.getenv("WORK_DIR", str(ROOT / "work")))
OUTPUT_BASE = Path(os.getenv("OUTPUT_BASE", str(ROOT / "clips")))
STATE_FILE = Path(os.getenv("STATE_FILE", str(ROOT / "state.json")))
LOG_FILE = Path(os.getenv("LOG_FILE", str(ROOT / "run.log")))
# rclone remote:path for Google Drive upload. EMPTY = Drive disabled: clips
# stay local (e.g. for GitHub Actions to attach them as downloadable
# artifacts) and state.json is persisted some other way (committed back to
# the repo in the Actions workflow). Set it (in .env / streamers env) to turn
# Drive back on for a VPS/local run.
RCLONE_REMOTE = os.getenv("RCLONE_REMOTE", "")

# Kick now requires yt-dlp to impersonate a real browser (TLS fingerprint) to
# download VODs — this needs the curl_cffi package (in requirements.txt). Set
# to a yt-dlp impersonate target ("chrome", "safari", ...) or empty to disable.
YTDLP_IMPERSONATE = os.getenv("YTDLP_IMPERSONATE", "chrome")

# TikTok app credentials (optional — if unset, TikTok upload is skipped and
# clips just go to Drive as before). Values live in .env, never in code.
TIKTOK_CLIENT_KEY = os.getenv("TIKTOK_CLIENT_KEY", "").strip()
TIKTOK_CLIENT_SECRET = os.getenv("TIKTOK_CLIENT_SECRET", "").strip()
TIKTOK_REDIRECT_URI = os.getenv(
    "TIKTOK_REDIRECT_URI", "http://localhost:8080/callback"
).strip()

# Per-streamer defaults. Any streamer entry can override any of these.
DEFAULTS: dict = {
    "num_clips": int(os.getenv("NUM_CLIPS", "10")),
    "clip_seconds": int(os.getenv("CLIP_SECONDS", "40")),
    "max_height": int(os.getenv("MAX_HEIGHT", "480")),
    # Skip VODs longer than this, so 24-48h marathons never blow up a run.
    "max_stream_minutes": int(os.getenv("MAX_STREAM_MINUTES", "180")),
    "num_laugh_clips": int(os.getenv("NUM_LAUGH_CLIPS", "2")),
    "laugh_candidates": int(os.getenv("LAUGH_CANDIDATES", "25")),
    # TikTok's unaudited inbox flow allows only 5 pending drafts / 24h per
    # account, so we push at most this many of the best clips to drafts and
    # leave the rest in Drive.
    "tiktok_drafts": int(os.getenv("TIKTOK_DRAFTS", "5")),
    # Snap clip start/end to speech pauses so clips don't begin/end mid-word.
    "snap_boundaries": os.getenv("SNAP_BOUNDARIES", "1") not in ("0", "false", "False"),
    # Transparent 1080x1920 PNG composited on every clip (branding). Empty = none.
    "frame_overlay_path": os.getenv("FRAME_OVERLAY_PATH", "").strip(),
    # Which TikTok token file to upload this streamer's clips with. Empty =
    # don't post to TikTok for this streamer (Drive only).
    "tiktok_token_file": "",
    # Transcription / caption language passed to Whisper.
    "language": os.getenv("CLIP_LANGUAGE", "mk"),
}


def _resolve_path(p: str) -> str:
    """Make a configured path absolute relative to the repo root if needed."""
    if not p:
        return ""
    path = Path(p)
    return str(path if path.is_absolute() else (ROOT / path))


def load_streamers() -> list[dict]:
    """
    Returns a list of fully-resolved, enabled streamer configs (defaults
    merged in). Each dict is self-contained: main.py can read everything it
    needs for one streamer from it.
    """
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text())
        except json.JSONDecodeError as e:
            raise SystemExit(f"streamers.json is not valid JSON: {e}")

    file_defaults = {**DEFAULTS, **(data.get("defaults") or {})}
    streamers = data.get("streamers")

    # A global VOD_URL_OVERRIDE (env or workflow input) forces processing of
    # one specific VOD, bypassing the "latest VOD" lookup and the length cap.
    # Handy for testing or manually clipping a chosen stream.
    env_vod_override = os.getenv("VOD_URL_OVERRIDE", "").strip()

    if not streamers:
        # Back-compat: single streamer from env.
        channel = os.getenv("KICK_CHANNEL", "").strip()
        if not channel:
            raise SystemExit(
                "No streamers configured. Create streamers.json (see "
                "streamers.example.json) or set KICK_CHANNEL in .env."
            )
        streamers = [{"channel": channel}]

    resolved: list[dict] = []
    for s in streamers:
        if not s.get("enabled", True):
            continue
        merged = {**file_defaults, **s}
        if "channel" not in merged or not merged["channel"]:
            raise SystemExit(f"A streamer entry is missing 'channel': {s}")
        merged["frame_overlay_path"] = _resolve_path(merged.get("frame_overlay_path", ""))
        if merged.get("tiktok_token_file"):
            merged["tiktok_token_file"] = _resolve_path(merged["tiktok_token_file"])
        # Optional manual VOD override: per-streamer value wins, else the
        # global env/workflow override applies to all streamers.
        merged["vod_url_override"] = str(
            merged.get("vod_url_override", "") or env_vod_override
        ).strip()
        resolved.append(merged)

    if not resolved:
        raise SystemExit("streamers.json has no enabled streamers.")
    return resolved
