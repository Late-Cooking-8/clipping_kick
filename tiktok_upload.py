"""
TikTok "upload to inbox" (draft) uploader.

What this does: pushes a finished clip into the owner's TikTok drafts via the
official Content Posting API. The clip shows up as a notification/draft in
the TikTok app; the owner opens it, writes the Macedonian caption, picks
visibility, and posts. Nothing is posted publicly without a human.

Why the inbox/draft flow (not direct post): an UNAUDITED developer app can
use it for its own authorized account(s) — no app audit required — whereas
direct public posting forces private visibility until audited. Docs:
  https://developers.tiktok.com/docs/en/content-posting-api-get-started-upload-content
  https://developers.tiktok.com/docs/en/content-posting-api-media-transfer-guide
  https://developers.tiktok.com/docs/en/oauth-user-access-token-management

Limits worth knowing (unaudited): at most 5 PENDING drafts / 24h per account
(a draft you haven't finished in-app counts as pending) and 6 requests/min.
main.py only pushes the top few clips per run to stay under this.

Credentials: TIKTOK_CLIENT_KEY / TIKTOK_CLIENT_SECRET come from the env
(.env). Per-account tokens live in a JSON token file created once by
tiktok_auth.py. This module never logs secrets.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import requests

import config

OAUTH_TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
INBOX_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/"
STATUS_FETCH_URL = "https://open.tiktokapis.com/v2/post/publish/status/fetch/"

CHUNK_SIZE = 64 * 1024 * 1024          # 64 MB — API max per non-final chunk
MAX_SINGLE = 64 * 1024 * 1024          # <= this uploads in one shot
MAX_FILE = 4 * 1024 * 1024 * 1024      # 4 GB hard API limit


class TikTokError(RuntimeError):
    pass


# ---------------------------------------------------------------- tokens ----

def _load_tokens(token_file: Path) -> dict:
    if not token_file.exists():
        raise TikTokError(
            f"No TikTok token file at {token_file}. Run tiktok_auth.py once "
            f"to authorize this account."
        )
    return json.loads(token_file.read_text())


def _save_tokens(token_file: Path, tokens: dict) -> None:
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text(json.dumps(tokens, indent=2))
    try:
        token_file.chmod(0o600)
    except OSError:
        pass


def _refresh(token_file: Path, tokens: dict) -> dict:
    if not (config.TIKTOK_CLIENT_KEY and config.TIKTOK_CLIENT_SECRET):
        raise TikTokError("TIKTOK_CLIENT_KEY / TIKTOK_CLIENT_SECRET not set in env.")
    resp = requests.post(
        OAUTH_TOKEN_URL,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "client_key": config.TIKTOK_CLIENT_KEY,
            "client_secret": config.TIKTOK_CLIENT_SECRET,
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
        },
        timeout=30,
    )
    data = resp.json()
    if "access_token" not in data:
        raise TikTokError(
            f"Token refresh failed ({data.get('error')}: "
            f"{data.get('error_description')}). You may need to re-run "
            f"tiktok_auth.py to re-authorize."
        )
    now = time.time()
    # Refresh tokens ROTATE — persist the new one or future refreshes fail.
    merged = {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token", tokens["refresh_token"]),
        "open_id": data.get("open_id", tokens.get("open_id")),
        "scope": data.get("scope", tokens.get("scope")),
        "access_expires_at": now + int(data.get("expires_in", 7200)) - 60,
        "refresh_expires_at": now + int(data.get("refresh_expires_in", 0)) - 60
        if data.get("refresh_expires_in")
        else tokens.get("refresh_expires_at"),
    }
    _save_tokens(token_file, merged)
    return merged


def get_valid_access_token(token_file: Path) -> str:
    """Returns a usable access token, refreshing (and persisting) if expired."""
    tokens = _load_tokens(token_file)
    if time.time() >= tokens.get("access_expires_at", 0):
        tokens = _refresh(token_file, tokens)
    return tokens["access_token"]


# ---------------------------------------------------------------- upload ----

def _chunk_plan(size: int) -> tuple[int, int]:
    """Returns (chunk_size, total_chunk_count) per the API's chunking rules."""
    if size <= MAX_SINGLE:
        return size, 1
    chunk_size = CHUNK_SIZE
    total = size // chunk_size  # floor; remainder merges into the final chunk
    return chunk_size, max(1, total)


def upload_to_inbox(
    token_file: Path, video_path: Path, poll: bool = True, poll_timeout: float = 120.0
) -> str:
    """
    Uploads `video_path` to the account's TikTok inbox as a draft.
    Returns the publish_id. Raises TikTokError on failure.
    """
    video_path = Path(video_path)
    size = video_path.stat().st_size
    if size == 0:
        raise TikTokError(f"{video_path} is empty.")
    if size > MAX_FILE:
        raise TikTokError(f"{video_path} is {size} bytes — over TikTok's 4GB limit.")

    access_token = get_valid_access_token(token_file)
    chunk_size, total_chunks = _chunk_plan(size)

    init = requests.post(
        INBOX_INIT_URL,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
        },
        json={
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": chunk_size,
                "total_chunk_count": total_chunks,
            }
        },
        timeout=30,
    )
    init_data = init.json()
    err = (init_data.get("error") or {})
    if err.get("code") not in (None, "ok"):
        raise TikTokError(
            f"inbox init failed: {err.get('code')} — {err.get('message')}"
        )
    upload_url = (init_data.get("data") or {}).get("upload_url")
    publish_id = (init_data.get("data") or {}).get("publish_id")
    if not upload_url or not publish_id:
        raise TikTokError(f"inbox init returned no upload_url/publish_id: {init_data}")

    with open(video_path, "rb") as f:
        for i in range(total_chunks):
            start = i * chunk_size
            # Last chunk absorbs any remainder.
            length = size - start if i == total_chunks - 1 else chunk_size
            f.seek(start)
            data = f.read(length)
            end = start + len(data) - 1
            put = requests.put(
                upload_url,
                headers={
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(data)),
                    "Content-Range": f"bytes {start}-{end}/{size}",
                },
                data=data,
                timeout=300,
            )
            if put.status_code not in (200, 201, 206):
                raise TikTokError(
                    f"chunk {i + 1}/{total_chunks} upload failed "
                    f"(HTTP {put.status_code}): {put.text[:300]}"
                )

    if poll:
        _poll_status(access_token, publish_id, poll_timeout)
    return publish_id


def _poll_status(access_token: str, publish_id: str, timeout: float) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        resp = requests.post(
            STATUS_FETCH_URL,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json; charset=UTF-8",
            },
            json={"publish_id": publish_id},
            timeout=30,
        )
        data = (resp.json().get("data") or {})
        status = data.get("status")
        # For the inbox flow, SEND_TO_USER_INBOX means it's a draft now.
        if status in ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"):
            return
        if status == "FAILED":
            raise TikTokError(f"TikTok reported FAILED for {publish_id}: {data}")
        time.sleep(3)
    # Not fatal: upload succeeded; status just didn't flip in time.
    return
