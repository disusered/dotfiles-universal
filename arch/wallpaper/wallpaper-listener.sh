#!/usr/bin/env bash

SOCKET="$XDG_RUNTIME_DIR/hypr/$HYPRLAND_INSTANCE_SIGNATURE/.socket2.sock"
LOCK="$XDG_RUNTIME_DIR/wallpaper-listener.lock"

apply_wallpaper() {
  (
    flock --nonblock 9 || return
    sleep 2
    cfg wallpaper --apply
  ) 9>"$LOCK"
}

socat -u "UNIX-CONNECT:$SOCKET" - | while IFS= read -r line; do
  event="${line%%>>*}"
  payload="${line#*>>}"
  case "$payload" in
    studio-2x|*,studio-2x,*)
      continue
      ;;
  esac
  case "$event" in
    monitoradded*|monitorremoved*)
      apply_wallpaper &
      ;;
  esac
done
