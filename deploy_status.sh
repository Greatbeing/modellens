#!/usr/bin/env bash
# deploy_status.sh — trigger the GitHub Pages deployment.
#
# The landing page (site/) and the static API (built from audits/) are published
# by .github/workflows/pages.yml on every push to main that touches site/,
# audits/, make_api.py or the workflow itself. This script remains as a manual
# trigger for old instructions; it no longer renders or pushes anything itself,
# so it can never overwrite the site with the old STATUS.md page.
set -euo pipefail

REPO="${MODELLENS_REPO:-Greatbeing/modellens}"
command -v gh >/dev/null || { echo "gh not installed"; exit 1; }

gh workflow run pages.yml --repo "$REPO" --ref main
echo "Triggered pages.yml on $REPO"
echo "Workflow: https://github.com/$REPO/actions/workflows/pages.yml"
echo "Site:     https://greatbeing.github.io/modellens/"
