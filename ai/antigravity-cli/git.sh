#!/usr/bin/env sh
# Select Antigravity's on-disk signing config when the IDE or CLI did not set GIT_CONFIG_GLOBAL.
: "${GIT_CONFIG_GLOBAL:=$HOME/.dotfiles/tools/git/agents/antigravity.gitconfig}"
export GIT_CONFIG_GLOBAL
case "$0" in
  */*) self_dir=${0%/*} ;;
  *) self_dir=$HOME/.gemini/antigravity/bin ;;
esac
self_dir=${self_dir%/}
clean_path=
old_ifs=$IFS
IFS=:
for dir in $PATH; do
  dir_norm=${dir%/}
  [ -n "$dir_norm" ] && [ "$dir_norm" != "$self_dir" ] && clean_path="${clean_path:+$clean_path:}$dir"
done
IFS=$old_ifs
PATH=${clean_path:-/usr/local/bin:/usr/bin:/bin} exec git "$@"
