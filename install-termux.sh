#!/usr/bin/env bash
# snagbox installer for Termux:  bash install-termux.sh
set -e
[ -n "$PREFIX" ] && [ -d "$PREFIX/bin" ] || { echo "✗ This installer is for Termux."; exit 1; }
here="$(cd "$(dirname "$0")" && pwd)"

echo "▶ 1/5 Updating Termux packages (also fixes the aria2 'libssl' error)"
pkg update -y
pkg upgrade -y

echo "▶ 2/5 Installing packages"
pkg install -y python ffmpeg aria2 curl termux-tools nodejs

echo "▶ 3/5 Storage access"
if [ ! -d "$HOME/storage/downloads" ]; then
  termux-setup-storage || true
  sleep 3
fi

echo "▶ 4/5 Installing snagbox (pip)"
# NOTE: never run 'pip install --upgrade pip' in Termux, it is blocked on purpose.
if [ -f "$here/pyproject.toml" ]; then
  python -m pip install -U "$here"
else
  python -m pip install -U snagbox
fi

echo "▶ 5/5 Checking"
dl doctor || true
echo
echo "✓ Done. Try:  dl fm \"URL\"   then   dl get 720"
