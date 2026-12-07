#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
plugins_dir="${script_dir}/../claude-plugins"
artifact_dir="${script_dir}/dist"
mkdir -p -- "${artifact_dir}"

package() {
  local source_dir="$1"
  local name artifact stage
  name="$(basename -- "${source_dir}")"
  artifact="${artifact_dir}/${name}.zip"
  stage="$(mktemp -d)"
  cp -RL -- "${source_dir}/." "${stage}/"
  rm -f -- "${artifact}"
  (cd -- "${stage}" && zip -q -r "${artifact}" .)
  rm -rf -- "${stage}"
  printf '%s\n' "${artifact}"
}

for skill in "${plugins_dir}"/*/skills/*/; do
  package "${skill%/}"
done
