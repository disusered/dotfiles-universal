# agy and antigravity have no env setting, so select their signing key here.
agy() {
  GIT_CONFIG_GLOBAL="$HOME/.dotfiles/tools/git/agents/antigravity.gitconfig" command agy "$@"
}

antigravity() {
  GIT_CONFIG_GLOBAL="$HOME/.dotfiles/tools/git/agents/antigravity.gitconfig" command antigravity "$@"
}
