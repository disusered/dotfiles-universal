# Iteramind's Google Cloud CLI MCP server (https://cloudcli.googleapis.com/mcp)
# signs in through the "Iteramind MCP" OAuth client in iteramind-workspace-mcp.
# Codex reads an OAuth client secret only from config, and both config layers
# here are tracked (the dotfiles user config and the Iteramind repository), so
# Codex runs inside the Iteramind workspace get the whole server definition as
# -c overrides, with the secret read from an untracked local file. This also
# covers the child repositories under projects/, which the root .codex config
# does not reach.

_iteramind_gcloud_codex_secret_file="$HOME/.config/iteramind/mcp-oauth-client-secret"

_iteramind_gcloud_codex_applies() {
  case "$PWD" in
    "$HOME/Development/ITERAMIND"|"$HOME/Development/ITERAMIND"/*) ;;
    *) return 1 ;;
  esac
  [ -r "$_iteramind_gcloud_codex_secret_file" ]
}

_iteramind_gcloud_codex_overrides() {
  local secret
  secret="$(<"$_iteramind_gcloud_codex_secret_file")"
  reply=(
    -c 'mcp_servers.gcloud.url="https://cloudcli.googleapis.com/mcp"'
    -c 'mcp_servers.gcloud.default_tools_approval_mode="writes"'
    -c 'mcp_servers.gcloud.oauth.client_id="496531722008-7prvlafq7omuchdmpmhhufc5kpgfi0go.apps.googleusercontent.com"'
    -c 'mcp_servers.gcloud.oauth.callback_url="http://127.0.0.1:43142/callback"'
    -c 'mcp_servers.gcloud.oauth.callback_port=43142'
    -c "mcp_servers.gcloud.oauth.client_secret=\"$secret\""
  )
}

if whence -w _openviking_codex_exec >/dev/null 2>&1; then
  # The OpenViking wrapper defines codex() as `_openviking_codex_exec codex "$@"`.
  functions -c _openviking_codex_exec _iteramind_gcloud_codex_exec_upstream
  _openviking_codex_exec() {
    local cmd="$1"
    shift
    if [ "$cmd" = codex ] && _iteramind_gcloud_codex_applies; then
      local -a reply
      _iteramind_gcloud_codex_overrides
      _iteramind_gcloud_codex_exec_upstream "$cmd" "${reply[@]}" "$@"
    else
      _iteramind_gcloud_codex_exec_upstream "$cmd" "$@"
    fi
  }
else
  codex() {
    if _iteramind_gcloud_codex_applies; then
      local -a reply
      _iteramind_gcloud_codex_overrides
      command codex "${reply[@]}" "$@"
    else
      command codex "$@"
    fi
  }
fi
