#!/bin/bash
# Run this ON THE VM after you've SSH'd in and uploaded this folder to your
# home directory (e.g. via: scp -r clipping_kick ubuntu@<vm-ip>:~/)
#
#   cd ~/clipping_kick && chmod +x deploy.sh && ./deploy.sh
#
# This does everything except the interactive logins (Google Drive + TikTok),
# which need a browser — see the message at the end and SETUP.md.

set -e

echo "== Installing system packages =="
sudo apt update
sudo apt install -y python3-pip python3-venv ffmpeg curl unzip

echo "== Installing yt-dlp =="
sudo curl -L https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp -o /usr/local/bin/yt-dlp
sudo chmod a+rx /usr/local/bin/yt-dlp

echo "== Installing rclone =="
curl https://rclone.org/install.sh | sudo bash

echo "== Setting timezone to Europe/Skopje =="
sudo timedatectl set-timezone Europe/Skopje

echo "== Setting up Python virtual environment =="
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

echo "== Bootstrapping config files =="
if [ ! -f .env ]; then cp .env.example .env; echo "  created .env (edit it!)"; fi
if [ ! -f streamers.json ]; then cp streamers.example.json streamers.json; echo "  created streamers.json (edit it!)"; fi
mkdir -p tiktok_tokens
chmod 600 .env || true
chmod 700 tiktok_tokens || true

echo ""
echo "############################################################"
echo "Almost done. Remaining manual steps (need a browser):"
echo ""
echo "1) Connect Google Drive:"
echo "     rclone config"
echo "     -> n (new remote), name it exactly: gdrive"
echo "     -> Google Drive; leave client_id/secret blank; scope: drive"
echo "     -> 'Use auto config?' -> n (headless server), follow the prompt"
echo "   Then create a 'KickClips' folder in that Drive account."
echo ""
echo "2) (Optional) TikTok drafts — see SETUP.md section 3:"
echo "     - create a TikTok PRODUCTION app, request scope video.upload"
echo "     - put TIKTOK_CLIENT_KEY / TIKTOK_CLIENT_SECRET in .env"
echo "     - authorize once:  python3 tiktok_auth.py tiktok_tokens/ritkomdfk.json"
echo "   (Skip this and clips just go to Drive.)"
echo ""
echo "3) Edit streamers.json (which channels) and .env (paths/secrets)."
echo ""
echo "4) Test manually:"
echo "     source venv/bin/activate && python3 main.py"
echo ""
echo "5) Schedule daily at 3AM Skopje time:"
echo "     crontab -e"
echo "     0 3 * * * cd $(pwd) && $(pwd)/venv/bin/python3 $(pwd)/main.py >> $(pwd)/cron.log 2>&1"
echo "############################################################"
