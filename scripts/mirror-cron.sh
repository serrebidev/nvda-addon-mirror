#!/bin/bash
# Scheduled NVDA add-on mirror refresh: pull, test, build, audit, deploy.
#
# Runs on the owner's server from a systemd timer (see scripts/systemd/).
# Build caches live in the repo directory, so unchanged add-ons are not
# re-downloaded between runs. Failures abort the deploy; the live site keeps
# serving the last good build.
#
# Environment (all optional):
#   MIRROR_REPO_DIR   repo checkout (default /opt/nvda-addon-mirror)
#   MIRROR_WEBROOT    deployed site root (default /var/www/nvda-addon-mirror)
#   MIRROR_LOG        log file (default /var/log/nvda-addon-mirror.log)
#   FORGEJO_TOKEN_FILE  file holding a Forgejo token for the
#                       translation-gap issue sync (default
#                       /root/.config/nvda-addon-mirror/forgejo-token)
set -u

REPO_DIR="${MIRROR_REPO_DIR:-/opt/nvda-addon-mirror}"
WEBROOT="${MIRROR_WEBROOT:-/var/www/nvda-addon-mirror}"
LOG="${MIRROR_LOG:-/var/log/nvda-addon-mirror.log}"
TOKEN_FILE="${FORGEJO_TOKEN_FILE:-/root/.config/nvda-addon-mirror/forgejo-token}"
LOCK_FILE="$REPO_DIR/.mirror-cron.lock"

log() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') $*"
}

# Each run appends about 2000 lines; keep the newest 5 MB once it passes 20 MB.
if [ "$(stat -c%s "$LOG" 2>/dev/null || echo 0)" -gt 20000000 ]; then
    tail -c 5000000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
fi
exec >>"$LOG" 2>&1
log "--- refresh start ---"

# One run at a time; a second trigger while a build runs is skipped, and the
# next timer tick retries.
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
# hour cannot cover the scan). Reuses the host's existing gh OAuth token,
# but only after the API accepts it: a dead token fails every call, while
# no token lets the build fall back to its reduced unauthenticated scan.
if [ -z "${GITHUB_TOKEN:-}" ] && [ -f /root/.config/gh/hosts.yml ]; then
    CANDIDATE="$(awk '/oauth_token:/ {print $2; exit}' /root/.config/gh/hosts.yml)"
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

log "running tests"
# Tests never see production secrets: a test that reaches for VT_API_KEY
# would spend the real VirusTotal quota.
if ! env -u VT_API_KEY -u MIRROR_VT_CALLS_PER_BUILD python3 -W error -m unittest discover -s tests; then
    log "TESTS FAILED; keeping the last deployed site"
    exit 1
fi

log "building mirror"
REDUCED=0
if ! python3 mirror.py --out public; then
    # The usual cause is GitHub API quota during the author backfill: a
    # failed run still saves the release states it verified (see
    # fetch_github_owners), so retries converge. Meanwhile publish what
    # verified rather than nothing; stats.json records the reduced source
    # list and the backfill notice below says so on the human pages.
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
        # No issue token: the log lines are the queue of record.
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
PUSH_TOKEN_FILE="${FORGEJO_PUSH_TOKEN_FILE:-/root/.config/nvda-addon-mirror/forgejo-push-token}"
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

log "deploying to $WEBROOT"
mkdir -p "$WEBROOT"
if ! rsync -a --delete --exclude '.well-known' public/ "$WEBROOT"/; then
    log "DEPLOY FAILED"
    exit 1
fi
if [ "$REDUCED" = "1" ]; then
    python3 scripts/backfill_banner.py "$WEBROOT" || true
fi

ACCEPTED="$(python3 -c 'import json; print(json.load(open("public/stats.json"))["accepted"])' 2>/dev/null || echo '?')"
if [ "$TRANSLATION_GAPS" = "1" ]; then
    log "refresh INCOMPLETE: translation gaps remain (named above); $ACCEPTED add-ons deployed"
    exit 1
fi
log "refresh done; $ACCEPTED add-ons deployed"
