"""
Kick highlight clipper — daily job, now multi-streamer.

For each enabled streamer in streamers.json:
  1. Check if the channel has a new (finished) VOD since last run.
  2. Skip it if it's longer than max_stream_minutes (default 180) so 24-48h
     marathons never blow up a run.
  3. Download it once (yt-dlp), capped at max_height.
  4. Score the audio (energy + transients + dynamics) for highlight moments,
     plus a laughter pass.
  5. Snap each clip's start/end to speech pauses (no more half-word cuts),
     cut and reframe to 9:16 vertical.
  6. Upload all clips to Google Drive (rclone), and push the best few to the
     streamer's TikTok drafts (if configured).
  7. Remember the VOD id per channel so tomorrow doesn't redo it.

Run manually first:  python3 main.py
Then schedule with cron (see README.md / deploy.sh).
"""

from __future__ import annotations

import json
import subprocess
from datetime import datetime
from pathlib import Path

import requests

import config
from config import (
    LOG_FILE,
    OUTPUT_BASE,
    RCLONE_REMOTE,
    STATE_FILE,
    WORK_DIR,
    YTDLP_IMPERSONATE,
)


def _impersonate_args() -> list[str]:
    """yt-dlp flags to impersonate a browser (required by Kick). Empty if off."""
    return ["--impersonate", YTDLP_IMPERSONATE] if YTDLP_IMPERSONATE else []
from highlights import find_highlight_windows
from hls_fetch import fetch_high_quality_window
from laughter_detect import find_laughter_windows
from speech import snap_window
from video import cut_and_reframe_clip, extract_audio

try:  # TikTok is optional — missing deps/creds must not break the clipper.
    from tiktok_upload import TikTokError, upload_to_inbox
except Exception:  # pragma: no cover
    upload_to_inbox = None

    class TikTokError(Exception):
        pass


def log(msg: str) -> None:
    line = f"[{datetime.now().isoformat(timespec='seconds')}] {msg}"
    print(line)
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_FILE, "a") as f:
        f.write(line + "\n")


# ------------------------------------------------------------------ state ----
# State is keyed by channel so streamers don't clobber each other:
#   {"ritkomdfk": {"last_vod_id": "..."}, "other": {...}}

def pull_state_from_drive() -> None:
    # When Drive is disabled (RCLONE_REMOTE empty), state is persisted another
    # way (e.g. committed back to the repo by the CI workflow) and the local
    # state.json from checkout is already the source of truth.
    if not RCLONE_REMOTE:
        return
    try:
        subprocess.run(
            ["rclone", "copyto", f"{RCLONE_REMOTE}/state.json", str(STATE_FILE)],
            check=True, capture_output=True,
        )
    except subprocess.CalledProcessError:
        pass  # nothing on Drive yet — first run


def push_state_to_drive() -> None:
    if not RCLONE_REMOTE:
        return
    try:
        subprocess.run(
            ["rclone", "copyto", str(STATE_FILE), f"{RCLONE_REMOTE}/state.json"],
            check=True, capture_output=True,
        )
    except subprocess.CalledProcessError as e:
        log(f"WARNING: could not push state to Drive: {e}")


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            data = json.loads(STATE_FILE.read_text())
        except json.JSONDecodeError:
            return {}
        # Migrate the old single-streamer shape {"last_vod_id": ...}.
        if "last_vod_id" in data and all(
            not isinstance(v, dict) for v in data.values()
        ):
            return {"_legacy": data}
        return data
    return {}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2))


# -------------------------------------------------------------------- VOD ----

def get_latest_vod(channel: str, vod_url_override: str) -> dict | None:
    """
    Most recent FINISHED VOD for `channel` (skips an in-progress livestream).
    Fragile by nature — Kick has no official API. See git history / README
    if the JSON shape changes.
    """
    if vod_url_override:
        vod_id = vod_url_override.rstrip("/").split("/")[-1]
        hls_url = None
        # Best-effort: find this VOD in the channel's list to recover its HLS
        # source so clips can still use the high-quality fetch path.
        try:
            resp = requests.get(
                f"https://kick.com/api/v2/channels/{channel}/videos",
                headers={"User-Agent": "Mozilla/5.0"}, timeout=20,
            )
            for v in resp.json():
                if (v.get("video") or {}).get("uuid") == vod_id:
                    hls_url = v.get("source")
                    break
        except Exception:
            pass
        return {"id": vod_id, "url": vod_url_override, "hls_url": hls_url, "entry": {}}

    api_url = f"https://kick.com/api/v2/channels/{channel}/videos"
    resp = requests.get(api_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
    resp.raise_for_status()
    videos = resp.json()
    if not isinstance(videos, list) or not videos:
        return None

    finished = [v for v in videos if not v.get("is_live")]
    if not finished:
        return None

    latest = finished[0]
    vod_uuid = (latest.get("video") or {}).get("uuid")
    if not vod_uuid:
        return None

    return {
        "id": vod_uuid,
        "url": f"https://kick.com/{channel}/videos/{vod_uuid}",
        "hls_url": latest.get("source"),
        "entry": latest,
    }


def get_vod_duration_minutes(vod: dict) -> float | None:
    """
    Best-effort VOD length in minutes, used to enforce max_stream_minutes
    BEFORE downloading. Tries the Kick API payload first (various shapes,
    usually milliseconds), then falls back to a cheap yt-dlp metadata probe.
    Returns None if it genuinely can't tell (then we don't skip).
    """
    entry = vod.get("entry") or {}
    for raw in (
        entry.get("duration"),
        (entry.get("video") or {}).get("duration"),
        (entry.get("livestream") or {}).get("duration"),
    ):
        if isinstance(raw, (int, float)) and raw > 0:
            # Heuristic: big numbers are milliseconds, smaller are seconds.
            seconds = raw / 1000.0 if raw > 36000 else float(raw)
            return seconds / 60.0

    try:
        out = subprocess.run(
            ["yt-dlp", *_impersonate_args(), "--no-warnings", "--skip-download",
             "--print", "duration", vod["url"]],
            check=True, capture_output=True, text=True, timeout=120,
        )
        secs = float(out.stdout.strip().splitlines()[-1])
        return secs / 60.0
    except Exception:
        return None


def download_full_vod(vod_url: str, dest_path: Path, max_height: int) -> None:
    cmd = [
        "yt-dlp",
        *_impersonate_args(),
        "-f", f"bv*[height<={max_height}]+ba/best[height<={max_height}]",
        "-o", str(dest_path),
        vod_url,
    ]
    log(f"Downloading VOD (capped at {max_height}p): {vod_url}")
    subprocess.run(cmd, check=True)


# ------------------------------------------------------------------ clips ----

def _produce_clip(
    vod: dict, start: float, duration: float, raw_path: Path,
    clip_path: Path, overlay: str, label: str,
) -> bool:
    """HQ HLS fetch first, fall back to the capped local copy. True if made."""
    hq_concat = WORK_DIR / f"hq_{clip_path.stem}.ts"
    try:
        if not vod.get("hls_url"):
            raise RuntimeError("no hls_url available")
        trim_offset = fetch_high_quality_window(
            vod["hls_url"], start, int(round(duration)), hq_concat
        )
        cut_and_reframe_clip(
            hq_concat, trim_offset, duration, clip_path, overlay_path=overlay or None
        )
        return True
    except Exception as e:
        log(f"WARNING: HQ fetch failed for {label} ({e}) — falling back to local copy")
        try:
            cut_and_reframe_clip(
                raw_path, start, duration, clip_path, overlay_path=overlay or None
            )
            return True
        except subprocess.CalledProcessError as e2:
            log(f"WARNING: fallback cut also failed for {label}: {e2}")
            return False
    finally:
        hq_concat.unlink(missing_ok=True)


def _upload_drafts(s: dict, clips: list[Path], label_prefix: str) -> int:
    """Push the given clips to this streamer's TikTok drafts. Returns count."""
    token_file = s.get("tiktok_token_file")
    if not token_file or upload_to_inbox is None:
        return 0
    if not Path(token_file).exists():
        log(f"TikTok: no token file ({token_file}) — skipping TikTok, Drive only. "
            f"Run tiktok_auth.py to enable.")
        return 0
    if not (config.TIKTOK_CLIENT_KEY and config.TIKTOK_CLIENT_SECRET):
        log("TikTok: TIKTOK_CLIENT_KEY/SECRET not set — skipping TikTok.")
        return 0

    pushed = 0
    for clip in clips:
        try:
            pid = upload_to_inbox(Path(token_file), clip)
            pushed += 1
            log(f"TikTok draft created for {clip.name} (publish_id={pid})")
        except TikTokError as e:
            msg = str(e)
            log(f"TikTok: upload of {clip.name} failed: {msg}")
            # 5-pending-drafts/24h cap or rate limit — stop trying this run.
            if "pending_share" in msg or "rate_limit" in msg:
                log("TikTok: hit the pending-drafts/rate cap — remaining clips "
                    "stay in Drive only. Post the pending drafts from your phone.")
                break
    return pushed


def process_streamer(s: dict, state: dict) -> bool:
    """Returns True if this streamer hit a real ERROR (so the run can exit
    non-zero / show red). 'No new VOD' and 'over the cap' are NOT errors."""
    channel = s["channel"]
    st = state.setdefault(channel, {"last_vod_id": None})
    log(f"=== Streamer: {channel} ===")

    try:
        vod = get_latest_vod(channel, s.get("vod_url_override", ""))
    except Exception as e:
        log(f"[{channel}] VOD lookup failed: {e}")
        return True

    if vod is None:
        log(f"[{channel}] No finished VOD found (maybe didn't stream).")
        return False
    if vod["id"] == st.get("last_vod_id"):
        log(f"[{channel}] VOD {vod['id']} already processed. Nothing new.")
        return False

    cap = int(s["max_stream_minutes"])
    is_override = bool(s.get("vod_url_override"))
    dur_min = get_vod_duration_minutes(vod)
    if dur_min is not None and not is_override:
        log(f"[{channel}] VOD {vod['id']} ~{dur_min:.0f} min (cap {cap}).")
        if dur_min > cap:
            log(f"[{channel}] Over the {cap}-min cap — skipping this VOD and "
                f"marking it done (won't re-check daily).")
            st["last_vod_id"] = vod["id"]
            return False

    log(f"[{channel}] New VOD: {vod['id']}")
    clip_seconds = int(s["clip_seconds"])
    overlay = s.get("frame_overlay_path", "")
    language = s.get("language", "mk")

    raw_path = WORK_DIR / f"{channel}_{vod['id']}.mp4"
    audio_path = WORK_DIR / f"{channel}_{vod['id']}.wav"
    try:
        download_full_vod(vod["url"], raw_path, int(s["max_height"]))
        if raw_path.exists():
            size_gb = raw_path.stat().st_size / (1024 ** 3)
            log(f"[{channel}] Downloaded {size_gb:.2f} GB")
        extract_audio(raw_path, audio_path)
    except subprocess.CalledProcessError as e:
        log(f"[{channel}] ERROR preparing media: {e}")
        raw_path.unlink(missing_ok=True)
        audio_path.unlink(missing_ok=True)
        return True

    log(f"[{channel}] Scoring audio for highlights...")
    scored = find_highlight_windows(
        audio_path, num_windows=int(s["num_clips"]),
        window_seconds=clip_seconds, return_scores=True,
    )
    if not scored:
        log(f"[{channel}] No highlights found — skipping.")
        raw_path.unlink(missing_ok=True)
        audio_path.unlink(missing_ok=True)
        return False

    # Rank order (for which clips go to TikTok) vs time order (for filenames).
    ranked_starts = [start for start, _ in scored]
    windows = sorted(ranked_starts)
    top_for_tiktok = set(ranked_starts[: int(s["tiktok_drafts"])])

    # Laughter bonus clips.
    laugh_windows: list[float] = []
    if int(s["num_laugh_clips"]) > 0:
        try:
            candidates = find_highlight_windows(
                audio_path, num_windows=int(s["laugh_candidates"]),
                window_seconds=clip_seconds, min_gap_seconds=20,
            )
            laugh_windows = find_laughter_windows(
                audio_path, candidates, clip_seconds,
                exclude_starts=windows, max_results=int(s["num_laugh_clips"]),
                language=language,
            )
            log(f"[{channel}] Found {len(laugh_windows)} laughter moment(s)")
        except Exception as e:
            log(f"[{channel}] WARNING: laughter scan failed ({e})")

    date_str = datetime.now().strftime("%Y-%m-%d")
    out_dir = OUTPUT_BASE / channel / date_str
    out_dir.mkdir(parents=True, exist_ok=True)

    snap = bool(s.get("snap_boundaries", True))
    tiktok_clips: list[Path] = []
    made = 0

    def _emit(start: float, clip_path: Path, label: str, allow_tiktok: bool) -> None:
        nonlocal made
        use_start, use_dur = start, float(clip_seconds)
        if snap:
            try:
                use_start, use_dur = snap_window(
                    audio_path, start, clip_seconds, language=language
                )
            except Exception as e:
                log(f"[{channel}] snap failed for {label} ({e}) — using raw cut")
        if _produce_clip(vod, use_start, use_dur, raw_path, clip_path, overlay, label):
            made += 1
            if allow_tiktok:
                tiktok_clips.append(clip_path)

    for i, start in enumerate(windows, start=1):
        clip_path = out_dir / f"clip_{i:02d}.mp4"
        log(f"[{channel}] Cutting clip {i}/{len(windows)} @ {start:.1f}s")
        _emit(start, clip_path, f"clip {i}", allow_tiktok=(start in top_for_tiktok))

    for i, start in enumerate(laugh_windows, start=1):
        clip_path = out_dir / f"clip_extra_{i:02d}.mp4"
        log(f"[{channel}] Cutting bonus laughter clip {i} @ {start:.1f}s")
        _emit(start, clip_path, f"laughter clip {i}", allow_tiktok=False)

    audio_path.unlink(missing_ok=True)
    raw_path.unlink(missing_ok=True)

    if made == 0:
        log(f"[{channel}] All cuts failed — not uploading, not marking done.")
        return True

    if RCLONE_REMOTE:
        log(f"[{channel}] Uploading {made} clip(s) to Drive...")
        try:
            subprocess.run(
                ["rclone", "copy", str(out_dir), f"{RCLONE_REMOTE}/{channel}/{date_str}"],
                check=True, capture_output=True,
            )
        except subprocess.CalledProcessError as e:
            log(f"[{channel}] ERROR uploading to Drive: {e} — not marking done.")
            return True
        dest = "Drive"
    else:
        # No Drive: clips stay on disk for the CI workflow to attach as
        # downloadable artifacts.
        log(f"[{channel}] {made} clip(s) ready in {out_dir} (Drive disabled).")
        dest = str(out_dir)

    pushed = _upload_drafts(s, tiktok_clips, channel)
    if pushed:
        log(f"[{channel}] Pushed {pushed} clip(s) to TikTok drafts.")

    st["last_vod_id"] = vod["id"]
    log(f"[{channel}] Done — {made} clip(s) ({dest}), {pushed} to TikTok drafts.")
    return False


def main() -> None:
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    streamers = config.load_streamers()
    log(f"Starting run for {len(streamers)} streamer(s): "
        f"{', '.join(s['channel'] for s in streamers)}")

    pull_state_from_drive()
    state = load_state()

    any_error = False
    for s in streamers:
        try:
            if process_streamer(s, state):
                any_error = True
        except Exception as e:  # one streamer failing must not kill the rest
            log(f"[{s.get('channel','?')}] FATAL for this streamer: {e}")
            any_error = True
        finally:
            save_state(state)
            push_state_to_drive()

    log("Run complete.")
    if any_error:
        # Make a genuine failure show red in CI instead of a false "success".
        raise SystemExit("One or more streamers failed — see log above.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        log(f"FATAL ERROR: {e}")
        raise
