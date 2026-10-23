#!/usr/bin/env bash
# One-time setup for a fresh clone: git hooks, tools, Python and web dependencies. Safe to re-run.
set -euo pipefail
cd "$(dirname "$0")/.."
git config core.hooksPath .githooks
git config blame.ignoreRevsFile .git-blame-ignore-revs
git config pull.ff only
git config fetch.prune true
git config push.autoSetupRemote true
for tool in uv pnpm gitleaks gh wt; do
  command -v "$tool" >/dev/null || { echo "missing $tool: brew install ${tool/wt/worktrunk}" >&2; exit 1; }
done
uv sync --all-extras
(cd web && pnpm install --frozen-lockfile)
echo "dev setup done; hooks active from .githooks"
