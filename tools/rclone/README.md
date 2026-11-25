# rclone

This module installs `rclone` and `fuse3`, and manages user-scoped cloud mounts.

Credentials, OAuth sessions, and Apple's iCloud trust token stay in
`~/.config/rclone/rclone.conf`. They are not part of this repository.

## Google Drive

`rclone-gdrive.service` mounts the `GoogleDrive:` remote read/write at
`~/Google Drive` with `--vfs-cache-mode full`, sparse chunked reads, Google
Drive Changes API polling (`--poll-interval 1m`, `--dir-cache-time 72h`), and a
local VFS cache on `/data/cache/rclone` (capped at 100 GiB, 7-day max age,
preserving at least 50 GiB free on `/data`).

Run the guided setup wizard to create your own Google Cloud OAuth client ID
(required now that rclone's shared client ID is being retired), authenticate
`GoogleDrive:`, and enable the service:

```sh
~/.dotfiles/tools/rclone/scripts/setup-gdrive
```

Operational notes:

- Keep the personal Google Auth Platform app in **In production** status (no
  Google verification needed for personal use) so OAuth refresh tokens do not
  expire every 7 days.
- Google Drive enforces a 750 GiB/day per-user upload limit.
- Dolphin integration: `scripts/add-dolphin-place` adds `Google Drive` to
  `~/.local/share/user-places.xbel` (Places sidebar + KDE file dialogs) with the
  `folder-gdrive` icon, and KDE Solid also exposes the live FUSE mount under
  **Remote** once `rclone-gdrive.service` is running.
- Check quota, mount state, or refresh auth:

```sh
rclone about GoogleDrive:
systemctl --user status rclone-gdrive.service
rclone config reconnect GoogleDrive:
```

## iCloud Drive

Create or reconnect the `iCloud` remote interactively before enabling the
service:

```sh
rclone config
systemctl --user enable --now rclone-icloud.service
```

`rclone-icloud.service` mounts iCloud read/write at `~/iCloud Drive` and
restarts it after a failure. The `iclouddrive` backend is experimental, so an
expired Apple session may require `rclone config reconnect iCloud:`.
