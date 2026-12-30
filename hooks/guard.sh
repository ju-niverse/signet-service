#!/bin/sh
# Only a project with a run under way is guarded: the plugin is installed for every project.
folder=${CLAUDE_PROJECT_DIR:-$PWD}
[ -d "$folder/.qa-kb/.qa-runs" ] || exit 0
if ! command -v qah >/dev/null 2>&1; then
  echo "qah is not installed, so the write guard cannot run. Install it, or delete .qa-kb/.qa-runs to end the run." >&2
  exit 2 # the only status that stops the write
fi
qah gate --hook || exit 2
