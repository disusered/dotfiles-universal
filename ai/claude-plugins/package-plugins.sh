#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
artifact_dir="${script_dir}/dist"
mkdir -p -- "${artifact_dir}"

for plugin in "${script_dir}"/*/.claude-plugin/plugin.json; do
  source_dir="$(dirname -- "$(dirname -- "${plugin}")")"
  name="$(basename -- "${source_dir}")"
  artifact="${artifact_dir}/${name}.zip"
  stage="$(mktemp -d)"
  cp -RL -- "${source_dir}/." "${stage}/"
  rm -f -- "${artifact}"
  (cd -- "${stage}" && zip -q -r "${artifact}" .)
  rm -rf -- "${stage}"
  printf '%s\n' "${artifact}"
done
