#!/usr/bin/env bash
set -euo pipefail
module_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
yay -S --needed --noconfirm pianobooster qsynth soundfont-fluid pyside6 alsa-utils
if [[ $(pacman -Q linthesia 2>/dev/null || true) != 'linthesia 0.8.0.r195-1' ]]; then
  build_dir=$(mktemp -d)
  trap 'rm -rf -- "$build_dir"' EXIT
  cp "$module_dir/PKGBUILD" "$build_dir/PKGBUILD"
  cd "$build_dir"
  makepkg --syncdeps --install --noconfirm
fi
yay -S --needed --noconfirm musescore vmpk
python "$module_dir/configure-midi.py"
