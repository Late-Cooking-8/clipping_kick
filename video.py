"""
FFmpeg wrappers. FFmpeg is free/open-source — no paid cropping tool needed.
"""

import subprocess
from pathlib import Path


def extract_audio(video_path: Path, audio_path: Path) -> None:
    cmd = [
        "ffmpeg", "-y", "-i", str(video_path),
        "-vn", "-acodec", "pcm_s16le", "-ar", "22050", "-ac", "1",
        str(audio_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True)


# Vertical reframe filter, built once.
#   bg : the footage scaled to COVER the whole 1080x1920 frame, then cropped
#        to exact size, heavily blurred and darkened so it reads as a
#        backdrop and the foreground pops (cleaner than the old light blur).
#   fg : the original footage, full width minus a small margin, placed a
#        touch above centre (rule-of-thirds) — leaves breathing room at the
#        bottom for a caption/sticker added in the TikTok app.
# Nothing is stretched or cropped out of the foreground.
_BG = (
    "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,"
    "crop=1080:1920,boxblur=28:3,eq=brightness=-0.14:saturation=1.1[bg]"
)
_FG = "[0:v]scale=1040:-2[fg]"
_COMPOSE = "[bg][fg]overlay=(W-w)/2:(H-h)*0.40[framed]"
_BASE_FILTER = f"{_BG};{_FG};{_COMPOSE}"


def cut_and_reframe_clip(
    video_path: Path,
    start_seconds: float,
    duration_seconds: float,
    out_path: Path,
    overlay_path: str | None = None,
) -> None:
    """
    Cuts a segment from the (already-downloaded) local video file and
    reframes it to 1080x1920 (9:16) using a blurred, darkened copy of the
    same footage as background with the original centred on top — the
    standard vertical reformat for TikTok/Reels/Shorts, improved for
    contrast and a cleaner look.

    Operates on a local file only — no network calls here, which is what
    keeps N clips from becoming N downloads of the source stream.

    If `overlay_path` points to a transparent 1080x1920 PNG, it's
    composited on top last — the branded frame/logo.
    """
    if overlay_path and Path(overlay_path).exists():
        filter_complex = (
            _BASE_FILTER
            + ";[1:v]scale=1080:1920[ov];[framed][ov]overlay=0:0[out]"
        )
        cmd = [
            "ffmpeg", "-y",
            "-ss", str(start_seconds), "-t", str(duration_seconds),
            "-i", str(video_path),
            "-i", str(overlay_path),
            "-filter_complex", filter_complex,
            "-map", "[out]", "-map", "0:a?",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart",
            str(out_path),
        ]
    else:
        cmd = [
            "ffmpeg", "-y",
            "-ss", str(start_seconds), "-t", str(duration_seconds),
            "-i", str(video_path),
            "-filter_complex", _BASE_FILTER,
            "-map", "[framed]", "-map", "0:a?",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart",
            str(out_path),
        ]

    subprocess.run(cmd, check=True, capture_output=True)
