#!/bin/bash
# Scheduled NVDA add-on mirror refresh on the owner's Mac: pull, test,
# build, audit, deploy to the VPS webroot over SSH.
#
# Fallback for scripts/mirror-cron.sh, which has run on the VPS since
# 2026-12-26 to keep this traffic off the owner's home connection. Its launchd
# agent stays disabled while the VPS timer is on, so the two never spend
# GitHub/VirusTotal quota at the same time.
# Would run from launchd (scripts/launchd/com.serrebi.nvda-mirror-refresh.plist).
#
# Environment (all optional):
#   MIRROR_REPO_DIR     repo checkout (default ~/nvda-addon-mirror)
#   MIRROR_DEPLOY_HOST  ssh target holding the webroot (default root@100.103.9.33)
#   MIRROR_WEBROOT      deployed site root on that host (default /var/www/my_webapp/www)
#   MIRROR_LOG          log file (default ~/Library/Logs/nvda-addon-mirror.log)
#   MIRROR_ENV_FILE     file with VT_API_KEY etc (default ~/.config/nvda-addon-mirror/env)
set -u
export PATH="/opt/homebrew/bin:/opt/homebrew/opt/util-linux/bin:/usr/local/bin:$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

REPO_DIR="${MIRROR_REPO_DIR:-$HOME/nvda-addon-mirror}"
DEPLOY_HOST="${MIRROR_DEPLOY_HOST:-root@100.103.9.33}"
WEBROOT="${MIRROR_WEBROOT:-/var/www/my_webapp/www}"
LOG="${MIRROR_LOG:-$HOME/Library/Logs/nvda-addon-mirror.log}"
ENV_FILE="${MIRROR_ENV_FILE:-$HOME/.config/nvda-addon-mirror/env}"
TOKEN_FILE="${FORGEJO_TOKEN_FILE:-$HOME/.config/nvda-addon-mirror/forgejo-token}"
PUSH_TOKEN_FILE="${FORGEJO_PUSH_TOKEN_FILE:-$HOME/.config/nvda-addon-mirror/forgejo-push-token}"
DEPLOY_KEY="${MIRROR_DEPLOY_KEY:-$HOME/.ssh/nvda-mirror_ed25519}"
LOCK_FILE="$REPO_DIR/.mirror-cron.lock"

log() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') $*"
}

mkdir -p "$(dirname "$LOG")"
# Each run appends about 2000 lines; keep the newest 5 MB once it passes 20 MB.
if [ "$(stat -f%z "$LOG" 2>/dev/null || echo 0)" -gt 20000000 ]; then
    tail -c 5000000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
fi
exec >>"$LOG" 2>&1
log "--- refresh start (mac) ---"
# /usr/bin/python3 is Apple's 3.9; the PATH above makes this Homebrew's.
log "using $(command -v python3) ($(python3 --version 2>&1))"

if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
fi
# Values from the env file name the deploy target, not the local disk.
DEPLOY_HOST="${MIRROR_DEPLOY_HOST:-$DEPLOY_HOST}"
WEBROOT="${MIRROR_WEBROOT:-$WEBROOT}"

# One run at a time; a second trigger while a build runs is skipped, and the
# next launchd tick retries.
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    log "another refresh is running; skipping"
    exit 0
fi

cd "$REPO_DIR" || { log "cannot cd to $REPO_DIR"; exit 1; }

log "pulling latest main"
if ! git pull --ff-only origin main; then
    log "git pull failed; building from the current tree"
fi

# GitHub API access for author discovery (60 unauthenticated requests an
# hour cannot cover the scan). Reuses the host's gh OAuth token, but only
# after the API accepts it, exactly as the VPS script does.
if [ -z "${GITHUB_TOKEN:-}" ] && [ -f "$HOME/.config/gh/hosts.yml" ]; then
    CANDIDATE="$(awk '/oauth_token:/ {print $2; exit}' "$HOME/.config/gh/hosts.yml")"
    if [ -n "$CANDIDATE" ] && [ "$(curl -s --max-time 20 -o /dev/null \
        -w '%{http_code}' -H "Authorization: Bearer $CANDIDATE" \
        https://api.github.com/rate_limit)" = "200" ]; then
        GITHUB_TOKEN="$CANDIDATE"
        export GITHUB_TOKEN
        log "GitHub API token accepted"
    else
        log "stored GitHub token rejected by the API; building unauthenticated"
    fi
fi

# A Forgejo push token doubles as the API token for pinned/owner reads when
# no dedicated token is configured (public releases need none either way).
if [ -z "${FORGEJO_TOKEN:-}" ] && [ -f "$PUSH_TOKEN_FILE" ]; then
    FORGEJO_TOKEN="$(cat "$PUSH_TOKEN_FILE")"
    export FORGEJO_TOKEN
fi

log "running tests"
# Tests never see production secrets: a test that reaches for VT_API_KEY
# would spend the real VirusTotal quota.
if ! env -u VT_API_KEY -u MIRROR_VT_CALLS_PER_BUILD -u MIRROR_CLAMSCAN python3 -W error -m unittest discover -s tests; then
    log "TESTS FAILED; keeping the last deployed site"
    exit 1
fi

log "building mirror"
REDUCED=0
if ! python3 mirror.py --out public; then
    log "FULL BUILD FAILED; retrying without the github_owner source"
    if ! python3 mirror.py --out public \
        --sources official,bestmidi,ru,es,forgejo_owner,pinned; then
        log "BUILD FAILED; keeping the last deployed site"
        exit 1
    fi
    REDUCED=1
fi

log "auditing catalog"
if ! python3 -c 'import sys, mirror
problems = mirror.audit_catalog("public")
for problem in problems:
    print(problem)
if problems:
    sys.exit(1)
print("Catalog audit passed.")'; then
    log "AUDIT FAILED; keeping the last deployed site"
    exit 1
fi

# Translation gate: audit every row of the built catalog, fill any gaps
# through the owner's muse.ai agent in this same run, rebuild so the
# fixes land in this deploy, then audit again. The run does not report
# success while the auditor still finds gaps; a gap that cannot be fixed
# automatically is logged by add-on name with the reason.
log "refreshing translation overlay"
python3 auto_translate.py --addons public/addons.json || true
cp autoTranslations.json autoTranslationCache.json public/ 2>/dev/null || true

sync_translation_issue() {
    if [ -f "$TOKEN_FILE" ]; then
        FORGEJO_TOKEN="$(cat "$TOKEN_FILE")"
        export FORGEJO_TOKEN
        python3 translation_issue.py sync findings.json || true
    elif [ -f findings.json ]; then
        # No issue token: the log lines are the queue of record (same as VPS).
        python3 -c 'import json, translation_issue
translation_issue.log_queue(json.load(open("findings.json")))' || true
    fi
}

rm -f findings.json
log "auditing translations"
python3 audit_translations.py --addons public/addons.json --json findings.json || true
if [ ! -f findings.json ]; then
    log "TRANSLATION AUDIT DID NOT RUN; keeping the last deployed site"
    exit 1
fi
sync_translation_issue

# Automatic translation fill via the owner's muse.ai agent. Only missing
# fields are ever added; existing human text is never touched. Needs push
# access so the result commits and the rebuild below publishes it now.
# PUSH_TOKEN_FILE is set near the top of this script.
FILL_STATE="not-run"
if [ -f "$PUSH_TOKEN_FILE" ]; then
    FORGEJO_PUSH_TOKEN="$(cat "$PUSH_TOKEN_FILE")"
    export FORGEJO_PUSH_TOKEN
    FILL_OUT="$(python3 scripts/muse_translate.py findings.json --commit 2>&1)"
    FILL_RC=$?
    printf '%s\n' "$FILL_OUT" | tee muse-fill.log
    if [ "$FILL_RC" -ne 0 ]; then
        FILL_STATE="failed"
    elif printf '%s' "$FILL_OUT" | grep -q "added English for [1-9]"; then
        FILL_STATE="filled"
    else
        FILL_STATE="nothing-added"
    fi
else
    log "muse.ai translation fill skipped (no push token)"
fi

if [ "$FILL_STATE" = "filled" ]; then
    log "translations filled; rebuilding so the fixes land in this deploy"
    REDUCED=0
    if ! python3 mirror.py --out public; then
        log "REBUILD FAILED; retrying without the github_owner source"
        if ! python3 mirror.py --out public \
            --sources official,bestmidi,ru,es,forgejo_owner,pinned; then
            log "BUILD FAILED; keeping the last deployed site"
            exit 1
        fi
        REDUCED=1
    fi
    log "auditing rebuilt catalog"
    if ! python3 -c 'import sys, mirror
problems = mirror.audit_catalog("public")
for problem in problems:
    print(problem)
if problems:
    sys.exit(1)
print("Catalog audit passed.")'; then
        log "AUDIT FAILED; keeping the last deployed site"
        exit 1
    fi
    python3 auto_translate.py --addons public/addons.json || true
    cp autoTranslations.json autoTranslationCache.json public/ 2>/dev/null || true
fi

log "final translation audit"
rm -f findings.json
TRANSLATION_GAPS=0
if ! python3 audit_translations.py --addons public/addons.json --json findings.json; then
    TRANSLATION_GAPS=1
fi
if [ ! -f findings.json ]; then
    log "TRANSLATION AUDIT DID NOT RUN; keeping the last deployed site"
    exit 1
fi
sync_translation_issue
if [ "$TRANSLATION_GAPS" = "1" ]; then
    FILL_STATE="$FILL_STATE" python3 -c 'import json, os, re
state = os.environ.get("FILL_STATE", "not-run")
added, queued, capped = set(), set(), False
try:
    out = open("muse-fill.log", encoding="utf-8").read()
except OSError:
    out = ""
match = re.search(r"added English for \d+ add-ons: (.+)", out)
if match:
    added = {item.strip() for item in match.group(1).split(",")}
match = re.search(r"still queued for next run: (.+)", out)
if match:
    queued = {item.strip() for item in match.group(1).split(",")}
capped = "capping this run at" in out
for finding in json.load(open("findings.json")):
    addon_id = finding["addonId"]
    fields = ", ".join(sorted(finding.get("fields") or {}))
    if state == "not-run":
        reason = "automatic fill unavailable (no push token on this host)"
    elif state == "failed":
        reason = "the muse.ai fill failed this run; see its output above"
    elif addon_id in added:
        reason = "English was added to translations.json, but the rebuilt catalog still flags it"
    elif addon_id in queued:
        reason = "muse.ai returned no translation for it this run; still queued"
    elif capped:
        reason = "over the per-run fill cap; queued for the next run"
    else:
        reason = "no translation was added for it this run; still queued"
    print("TRANSLATION GAP REMAINS: %s (%s) -- %s" % (addon_id, fields, reason))'
fi

log "deploying to $DEPLOY_HOST:$WEBROOT"
# The site is 3 GB of JSON and this uplink also carries two live streams:
# uncompressed, a deploy took 20 minutes and starved them (2026-12-17).
if ! rsync -az --bwlimit=250 --delete --exclude '.well-known' \
    -e "ssh -i $DEPLOY_KEY -o BatchMode=yes" \
    public/ "$DEPLOY_HOST:$WEBROOT"/; then
    log "DEPLOY FAILED"
    exit 1
fi
if [ "$REDUCED" = "1" ]; then
    # backfill_banner.py edits a local webroot; on the Mac the reduced-build
    # banner cannot be applied remotely, so the log line above is the record.
    log "reduced build deployed (github_owner skipped)"
fi

ACCEPTED="$(python3 -c 'import json; print(json.load(open("public/stats.json"))["accepted"])' 2>/dev/null || echo '?')"
if [ "$TRANSLATION_GAPS" = "1" ]; then
    log "refresh INCOMPLETE: translation gaps remain (named above); $ACCEPTED add-ons deployed"
    exit 1
fi
log "refresh done; $ACCEPTED add-ons deployed"
