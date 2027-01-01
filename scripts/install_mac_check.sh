#!/usr/bin/env bash
# Install (or update) the 9:07 check on this Mac. Safe to run again after any change.
#
#   scripts/install_mac_check.sh                     restart a missing run, alert if that fails
#   scripts/install_mac_check.sh <owner/widget-repo> ...and make the card here when Databricks can't
#
# Everything is copied outside Desktop/Documents/Downloads, which macOS keeps background
# jobs from reading.
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
widget_repo=${1:-}
app="$HOME/Library/Application Support/garmin-lakehouse"
plist="$HOME/Library/LaunchAgents/com.garmin-lakehouse.ensure-daily-run.plist"
cli=$(dirname "$(command -v databricks)") || { echo "install the Databricks CLI first"; exit 1; }
for value in "$app" "$cli" "$HOME" "$widget_repo"; do
  case $value in *["|&<>"]*) echo "unsupported character in: $value"; exit 1 ;; esac
done

mkdir -p "$app" "$HOME/Library/Logs" "$HOME/Library/LaunchAgents"
cp "$repo/scripts/ensure_daily_run.py" "$app/"

if [[ -n $widget_repo ]]; then
  python="$app/fallback/venv/bin/python"
  mkdir -p "$app/fallback/src/garmin_lakehouse"
  cp "$repo"/src/garmin_lakehouse/*.py "$app/fallback/src/garmin_lakehouse/"
  if ! "$python" -c "import garminconnect, matplotlib, pyspark, requests" 2>/dev/null; then
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "needs Python 3.11+"; exit 1; }
    python3 -m venv "$app/fallback/venv"
    "$python" -m pip install --quiet -r "$repo/requirements-mac.txt"
  fi
fi

sed -e "s|REPO/scripts|$app|" -e "s|DATABRICKS|$cli|" -e "s|LOGS|$HOME/Library/Logs|g" \
    -e "s|WIDGET_REPO|$widget_repo|" "$repo/scripts/ensure_daily_run.plist.template" > "$plist"
plutil -lint -s "$plist"
launchctl unload "$plist" 2>/dev/null || true
launchctl load "$plist"
echo "installed: every day at 9:07${widget_repo:+, with the Mac fallback}"
