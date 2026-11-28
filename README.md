# Kick Highlight Clipper

> **New here / activating it? Read [SETUP.md](SETUP.md) first** — it's the
> short checklist of the only steps that need your logins (server, Google
> Drive, TikTok, which streamers).

Daily job: for each configured Kick channel, grabs the latest finished VOD,
scores the audio (energy + transients + dynamics) for the best moments, snaps
each clip to speech pauses so nothing cuts mid-word, cuts them into vertical
9:16 clips, uploads them all to Google Drive, and pushes the top few into your
TikTok **drafts** for you to caption and post. Runs unattended daily.

**What changed from the original single-streamer version**
- **Multiple streamers** via `streamers.json` (scale to ~5), each with its own
  settings and TikTok account.
- **Stream-length cap** (`max_stream_minutes`, default 180) so 24-48h
  marathons are skipped instead of blowing up a run.
- **No more half-word cuts** — clip start/end snap to speech pauses (Whisper).
- **Smarter highlight picking** — loudness + transients + local dynamics,
  not raw loudness alone.
- **Cleaner 9:16 framing** + branded overlay support.
- **TikTok draft upload** (optional) — official inbox flow, no app audit.
- **Runs on a VPS/cron**, not GitHub Actions (the old daily failures were a
  GitHub *billing* block, not a code bug).

Everything used here is free: FFmpeg (cropping/reframing), yt-dlp (download),
librosa (highlight detection), rclone (Drive upload).

Only downloads what's needed — the audio track for analysis, then just the
~10 short clip windows, never the full VOD — which keeps it light enough
for GitHub Actions' free runners even on very long streams.

---

## Option A — GitHub Actions (recommended: nothing to maintain)

1. **Push this folder to a new GitHub repo** (private is fine — nothing
   secret lives in the code, only in repo Secrets).
   `.github/workflows/daily-clip.yml` is already set up to run at 3AM
   Skopje time.

2. **Connect Google Drive, once, from your own laptop** (needs a browser
   for the OAuth login — can't be done inside GitHub Actions):
   ```bash
   rclone config
   ```
   - `n` → new remote, name it exactly `gdrive`
   - choose **Google Drive**
   - leave client_id/secret blank
   - scope: `drive`
   - `Use auto config?` → **y** (you have a browser locally) — it opens a
     login page, sign into the Drive account you want clips uploaded to
   - create a folder named `KickClips` in that Drive account

3. **Copy the resulting config into a GitHub secret**:
   - find the file: `cat ~/.config/rclone/rclone.conf` (Mac/Linux) or
     `%APPDATA%\rclone\rclone.conf` (Windows)
   - in your repo: **Settings → Secrets and variables → Actions → New
     repository secret**
   - name: `RCLONE_CONF`
   - value: paste the *entire contents* of that file

4. **Test it**: **Actions** tab → "Kick Highlight Clipper" → **Run
   workflow** (this is the manual `workflow_dispatch` trigger, so you
   don't have to wait for 3AM to see if it works). Check the run's logs
   and the `run.log` artifact, and confirm clips land in Drive.

5. Once a manual run works, you're done — `0 1 * * *` fires it daily at
   3AM Skopje time. No server, nothing to patch, nothing that can be off.

**Two things worth knowing:**
- GitHub Actions cron is UTC-only — see the comment in the workflow file
  for the DST adjustment needed twice a year (~2 minutes of work, twice a
  year).
- GitHub **auto-disables scheduled workflows after 60 days with no repo
  activity**. Any small commit resets that clock, so this only matters if
  you go completely quiet on the repo for two months straight.

Your Kick login (`RitkoClips90`) isn't used by this workflow — nothing in
the code calls it yet, per the note in `.env`.

---

## Option B — Your own VPS (Oracle Cloud, always free)

Same pipeline, self-hosted — useful if you'd rather have a persistent
machine you can also use for other things later.

> **Fastest path:** once your VM exists and you've `scp`'d this folder
> over, run `./deploy.sh` — it does steps 2, 3, 5 (partial) below in one
> go. Steps 1 and the Drive login still need to be done by hand.

### 1. Create the free VPS

1. Sign up at https://www.oracle.com/cloud/free/ (needs a card for identity
   verification, but the "Always Free" resources are never billed).
2. Create a Compute instance:
   - Shape: **VM.Standard.A1.Flex** (Ampere/ARM, Always Free — 4 OCPU / 24GB
     RAM available free) or **VM.Standard.E2.1.Micro** if you prefer x86.
   - Image: **Ubuntu 22.04**.
   - Add your SSH key during creation (or let Oracle generate one for you
     and download it).
3. Note the public IP address, then SSH in:
   ```
   ssh ubuntu@<your-vm-ip>
   ```

### 2. Install dependencies

```bash
sudo apt update
sudo apt install -y python3-pip python3-venv ffmpeg unzip

# yt-dlp is also pulled in via requirements.txt, but having it as a CLI
# tool too is convenient for testing:
sudo apt install -y curl
curl -L https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp -o /usr/local/bin/yt-dlp
sudo chmod a+rx /usr/local/bin/yt-dlp

# rclone (for the Google Drive upload)
curl https://rclone.org/install.sh | sudo bash
```

### 3. Set the server timezone to Macedonia

Cron runs on the server's local time, so set it once:

```bash
sudo timedatectl set-timezone Europe/Skopje
```

### 4. Connect Google Drive with rclone

```bash
rclone config
```
- `n` for new remote
- name it exactly `gdrive` (matches the default in `.env.example`)
- choose **Google Drive** from the storage type list
- leave `client_id` / `client_secret` blank (press Enter) to use rclone's
  default app
- scope: `drive` (full access) is simplest
- when it asks "Use auto config?", answer `n` since this is a headless
  server — it will print a command to run **on your own laptop** (which
  has a browser) to generate a login link. Run that, log in with the
  Google account whose Drive you want clips uploaded to, then paste the
  resulting token back into the server prompt.
- confirm, and you should see `gdrive` listed when you run `rclone listremotes`

Create the destination folder in that Drive account (e.g. a folder named
`KickClips`) so the path matches `RCLONE_REMOTE=gdrive:KickClips` in `.env`.

### 5. Deploy the project

Upload this whole `kick_clipper` folder to the server (`scp -r kick_clipper
ubuntu@<vm-ip>:~/`), then:

```bash
cd ~/kick_clipper
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
nano .env   # fill in / double check values
```

### 6. Test it manually first

```bash
source venv/bin/activate
python3 main.py
```

Watch `run.log` and check that clips land in `./clips/<today's date>/` and
then show up in your Google Drive folder. Fix anything that errors before
scheduling it — the most likely failure point is the Kick VOD lookup (see
the note in `main.py`'s `get_latest_vod()` docstring) since Kick doesn't
officially support this and can change things without notice. If auto-
detection ever stops finding VODs, set `VOD_URL_OVERRIDE` in `.env` to
that day's VOD URL directly (e.g.
`https://kick.com/ritkomdfk/videos/<uuid>`) as a manual fallback.

### 7. Schedule it for 3AM

```bash
crontab -e
```
Add:
```
0 3 * * * cd /home/ubuntu/kick_clipper && venv/bin/python3 main.py >> /home/ubuntu/kick_clipper/cron.log 2>&1
```

That's it — every morning at 3AM (Macedonia time), it checks for a new
VOD, and if there is one, the 10 clips will be waiting in your Drive
`KickClips/<date>` folder before your 9AM start.

## Notes / things you'll likely want to tune

- **Highlight detection** currently uses audio loudness/energy as the
  "interesting moment" signal — it's free and automatic but not perfect.
  You're already reviewing the 10 clips before posting, so treat it as a
  shortlist generator, not a final cut.
- **The vertical reframe** (`video.py`) uses a blurred-background style
  (standard for turning 16:9 streams into 9:16 without cropping anything
  out). Once you design a branded frame/logo (a transparent 1080x1920 PNG),
  point `FRAME_OVERLAY_PATH` at it in `.env` and it'll be composited onto
  every clip automatically.
- **Costs:** the VM, FFmpeg, yt-dlp, librosa, and rclone are all free. The
  only thing that would ever cost money is if you later swap the audio-
  energy highlight detection for AI-based judgment via the Claude API —
  optional, not required for this to work.
- **Legal:** only run this against channels that have actually given you
  permission to clip and repost their content.
