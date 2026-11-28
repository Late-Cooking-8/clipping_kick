# Setup — what YOU need to do to activate this

Everything is code-complete. These are the steps that need your logins / card
/ a browser, which an automated agent can't do for you. Do them once.

Order: **1 → 2 → 3 → 4**. After that it runs itself daily.

---

## 1. The server (Oracle Always-Free VM)

You chose a VPS over GitHub Actions (which was failing purely because of
GitHub billing, not the code). Oracle's Always-Free tier is a good fit.

1. Sign up: https://www.oracle.com/cloud/free/ (card needed for identity —
   the "Always Free" resources are never billed).
2. Create a Compute instance:
   - Shape **VM.Standard.A1.Flex** (ARM, 4 OCPU / 24 GB — plenty of headroom,
     so long streams won't OOM the way they did on GitHub's small runners).
   - Image **Ubuntu 22.04**.
   - Add your SSH key.
3. SSH in, upload this folder, run the deploy script:
   ```bash
   scp -r clipping_kick ubuntu@<vm-ip>:~/
   ssh ubuntu@<vm-ip>
   cd ~/clipping_kick && chmod +x deploy.sh && ./deploy.sh
   ```

> Prefer not to use Oracle? You can run the exact same thing on your Mac with
> `launchd`/cron instead — tell me and I'll give you that variant. Only catch:
> your Mac must be awake at run time.

---

## 2. Google Drive (rclone) — one browser login

On the VM:
```bash
rclone config
```
- `n` → new remote, name it exactly **gdrive**
- choose **Google Drive**, leave client_id/secret blank, scope **drive**
- `Use auto config?` → **n** (headless) and follow the printed steps on your
  laptop browser to get the token
- create a **KickClips** folder in that Drive account

Clips land in `KickClips/<channel>/<date>/`. This is your backup/review copy
even once TikTok is wired up.

---

## 3. TikTok drafts (optional but recommended)

Goal: clips auto-appear in your TikTok **drafts**; you add the Macedonian
caption + bio and post from your phone. No app audit required for this.

**a) Create the app** at https://developers.tiktok.com (logged in as you):
   - Create a **Production** app (NOT Sandbox — sandbox can't post).
   - Add products: **Login Kit** and **Content Posting API**.
   - Request scope: **`video.upload`**.
   - Add a redirect URI: **`http://localhost:8080/callback`**
     (if the portal only allows `https`, register your https URI instead —
     the auth script will then ask you to paste the redirected URL).
   - Copy the **Client key** and **Client secret**.

**b) Put the secrets in `.env`** on the VM (never commit, never paste to chat):
   ```
   TIKTOK_CLIENT_KEY=xxxxxxxx
   TIKTOK_CLIENT_SECRET=xxxxxxxx
   TIKTOK_REDIRECT_URI=http://localhost:8080/callback
   ```

**c) Authorize your account once.** Easiest on your laptop (has a browser):
   ```bash
   python3 tiktok_auth.py tiktok_tokens/ritkomdfk.json
   ```
   Log into the TikTok account the clips should go to, approve, done. Copy the
   resulting `tiktok_tokens/ritkomdfk.json` to the VM (same path). It
   auto-refreshes forever after this.

**Limits to know:** unaudited apps can have only **5 pending drafts / 24h** per
account. You make ~10 clips/stream, so the pipeline pushes the **top 5** to
drafts and keeps all 10 in Drive. Post the drafts from your phone to free the
quota for the next day.

---

## 4. Choose your streamers (`streamers.json`)

```json
{
  "defaults": { "num_clips": 10, "max_stream_minutes": 180, "tiktok_drafts": 5,
                "frame_overlay_path": "assets/overlay_rgba_fixed.png" },
  "streamers": [
    { "channel": "ritkomdfk", "enabled": true,
      "tiktok_token_file": "tiktok_tokens/ritkomdfk.json" }
  ]
}
```
To scale to 5 streamers: add more entries, each with its **own** Kick
`channel` and ideally its **own** `tiktok_token_file` (run step 3c once per
TikTok account — one TikTok account per streamer keeps each under the 5/day
cap). Set `enabled: false` to pause one without deleting it.

---

## Then: test + schedule

```bash
source venv/bin/activate
python3 main.py            # watch run.log; check Drive + TikTok drafts
crontab -e
# 0 3 * * * cd ~/clipping_kick && ~/clipping_kick/venv/bin/python3 ~/clipping_kick/main.py >> ~/clipping_kick/cron.log 2>&1
```

## What it costs you
- **AI tokens: $0.** Nothing calls a paid AI API — Whisper/librosa/ffmpeg/
  yt-dlp/rclone all run locally for free.
- **Server: $0** on Oracle Always-Free.
- **TikTok API: $0.** Just mind the 5-drafts/24h cap.
- The only thing that ever cost money was GitHub Actions minutes — and moving
  to the VPS removes that entirely.
