#!/bin/sh
# Run empowsec-directory-sync from cron.
#
# Secrets live in /etc/empowsec-directory-sync/env (owner root or the sync user, mode 600), e.g.
#   EMPOWSEC_API_KEY=csk_...
#   ENTRA_CLIENT_SECRET=...
# or as *_FILE variables pointing at files with mode 600.
set -eu

CONFIG_DIR=/etc/empowsec-directory-sync
STATE_DIR=/var/lib/empowsec-directory-sync
VENV=/opt/empowsec-directory-sync/.venv

set -a
. "$CONFIG_DIR/env"
set +a

mkdir -p "$STATE_DIR/reports"
umask 077
REPORT="$STATE_DIR/reports/$(date -u +%Y%m%dT%H%M%SZ).json"

# Start with "plan"; switch to "apply" and then add --allow-removals once the plans look right.
status=0
"$VENV/bin/empowsec-directory-sync" apply --config "$CONFIG_DIR/sync.yaml" --report "$REPORT" || status=$?

# Keep 30 days of reports (they contain e-mail addresses).
find "$STATE_DIR/reports" -name '*.json' -mtime +30 -delete

exit "$status"
