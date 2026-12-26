#!/usr/bin/env bash
# termux-dl installer — run inside Termux:  bash install.sh.
set -e

[ -n "$PREFIX" ] && [ -d "$PREFIX/bin" ] || { echo "✗ This installer is for Termux."; exit 1; }
here="$(cd "$(dirname "$0")" && pwd)"

echo "▶ 1/6 Updating Termux packages (this also fixes the aria2 'libssl' error)"
pkg update -y
pkg upgrade -y

echo "▶ 2/6 Installing packages"
pkg install -y python aria2 ffmpeg curl termux-tools unzip

echo "▶ 3/6 Storage access"
if [ ! -d "$HOME/storage/downloads" ]; then
  termux-setup-storage || true
  sleep 3
fi

echo "▶ 4/6 Installing yt-dlp + gdown (pip)"
# NOTE: do NOT run 'pip install --upgrade pip' in Termux — it is blocked on purpose.
python -m pip install -U yt-dlp gdown || {
  echo "pip failed, trying the Termux package for yt-dlp"
  pkg install -y python-yt-dlp || true
}

echo "▶ 5/6 Installing the 'dl' command"
install -m 755 "$here/dl" "$PREFIX/bin/dl"

echo "▶ 6/6 Checking aria2"
if ! aria2c --version >/dev/null 2>&1; then
  echo "aria2c is broken, reinstalling openssl + aria2"
  pkg install -y --reinstall openssl aria2 || true
fi

echo
dl doctor || true
echo
echo "✓ Done. Try:  dl fm \"URL\"   then   dl get 720"
