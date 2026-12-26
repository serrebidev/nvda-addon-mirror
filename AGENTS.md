# Working on this repo

Notes that are expensive to rediscover. Everything else is in `README.md`.

## Never re-download add-ons on a schedule

An add-on author emailed on 2026-09-05: data-centre IPs were pulling every
release asset every ten minutes. The build was re-verifying every cached
download URL each run with ranged GETs, and servers that ignore ranges served
the whole file.

Authors watch their download counters and pay for the bandwidth. Bulk periodic
re-downloads look like abuse.

- Downloads are gated by `cached_download()` — a 24h recheck, a conditional GET,
  and a 6h backoff after a failure — and by `cached_pinned_bundle()`, keyed on
  asset id, `updated_at` and size. Do not reintroduce per-run verification.
- `cached_download()` remembers every catalog version a URL's bytes were
  verified under (`versions`), never only the last. Catalogs disagree about
  one file (bestmidi partialLines 0.5, nvda.es 0.4); keying on one claim made
  each row look like a new release to the other, and 18 author files were
  downloaded twice every build until 2026-12-14.
- **Reading something new out of a bundle must not force a re-download.** The
  manifest version, the author's translations and the add-on's own name are all
  captured from bytes already being streamed for the SHA-256. Only a version no
  catalog states earns a forced fetch (`inspect=True`); everything else waits
  for the ordinary recheck, and coverage fills in over a day. Wiring a new
  capture into the forced path would refetch the whole catalog in one build.
- **The one exception is `manifest.ini` itself, and it is never a re-download.**
  A catalog row is only a claim: NVDA installs by what the manifest says. A
  wrong addonId or compatibility claim makes an add-on uninstallable, yet a
  release that answers 304 forever and a bundle over `MANIFEST_CAPTURE_LIMIT`
  never yield a body to read it from. So `read_manifest_by_range()` reads the zip
  directory and `manifest.ini` (2 requests, about 128 KB), once per URL.
  `read_unread_manifests()` does this in the next build rather than leave an ID
  wrong until the recheck; a failed read waits for the recheck. A 200 is closed
  unread and the refusal is remembered as `None`. Do not extend this to per-run
  checks or to locale files.
- `apply_manifest_claims()` publishes the corrected version while
  `cached_download()` keeps keying on `catalog_version`. Comparing the corrected
  one would look like a new release and re-download the bundle.
- The refresh runs on the hour and half hour from systemd on the owner's
  server (`scripts/mirror-cron.sh`, units in `scripts/systemd/`, copied to
  `/etc/systemd/system/`), using the server's gh token (5000 requests an
  hour). It moved off the Mac 2026-12-26 to free the owner's home connection;
  the Mac's launchd agents (`scripts/mirror-cron-mac.sh`) are a disabled
  fallback; never run both. Do
  not promise a ten-minute refresh anywhere; half-hourly is the honest number.
- **Stay comfortably under every GitHub limit (owner, 2026-11-12).** The
  owner's account was suspended 2026-11-09 for an unstated reason and the
  token is shared with the forgejo-github-sync job. First-time checks spend
  only quota above `GITHUB_QUOTA_RESERVE` (half the hourly 5000), and
  `_github_pace()` spaces API calls `GITHUB_MIN_REQUEST_INTERVAL` apart. Do
  not raise either to go faster; a slower backlog is the accepted cost.
- A build that cannot verify a repo reuses that repo's last verified
  `release_state` (`artifact_state` for `artifact_repositories`, which run
  first so a fresh quota verifies them). Pinned GitHub/Forgejo pins do the same through
  `_pinned_cached()` (`.bundlecache/pinnedState.json`): a 403/429/5xx or
  network fault reuses the last verified release list and fork verdict; a
  404 still fails. GitHub quota never blocks publication (2026-11-10): a
  rate-limited repo or pin with no verified state is skipped for one build
  and retried, while bestmidi and the other catalogs keep listing its
  add-ons. Blocking it used to fail the whole `github_owner` source, and the
  reduced cron fallback then dropped every GitHub author. Never trade
  catalog completeness for quiet logs. The same holds per asset: a new
  author asset that fails (403, 451, 5xx, a damaged zip) is skipped for one
  build by `_log_skipped_assets()`, never a source failure.
- A timeout, 408, 429 or 5xx on a file already verified for this version keeps
  it published for `DOWNLOAD_OUTAGE_GRACE_SECONDS`. nvda.ru times out from some
  runners while its files are fine. A 404 or a changed version is rejected at
  once. `download-failed` in the build log counts only those rejections.

## Forgejo authors

The owner's add-ons release on Forgejo (`git.serrebiradio.com`, user
`serrebi`), not GitHub. The `forgejo_owner` source scans the explicit
repository list in `forgejoOwners.json` — no account discovery, no token
needed for public releases — and outranks `github_owner` in dedupe, so a
Forgejo release always wins over its GitHub sibling. Its entries and
release state share `githubOwnerCache.json` under the `__forgejo__` key,
which the GitHub source carries through every cache write; keep it that
way (one file, one restore path — a second cache file would need its own
plumbing in the refresh script). A `pinned.json` entry names `"host": "forgejo"`
to pin a Forgejo release. Keep `githubOwners.json` free of owner repos:
every repo the owner publishes lives in `forgejoOwners.json`. A fork the
upstream author has overtaken does not belong there: the owner's old Reloq-C
1.2.3 dropped hozosch's 2.3.0 in dedupe and left bestmidi's 2.2.1 published
(2026-12-02).

## NVDA has no fallback of any kind

`{base}/{lang}/{channel}/{apiVersion}.json` is fetched with the running NVDA's
own language and API version. A 404 is an **empty Add-on Store**, not a
degraded one: no fallback to another version, and none to English.

So dropping a locale is never an option, and retiring an API version strands
everyone still on it. Every API version since 2025.1 is published
(`--api-version-years` 0, owner 2026-12-01). Each costs a full catalog copy
per locale (~120 MB); the site is on the owner's server, not GitHub Pages,
and has no size budget.

Patches count. NV Access listed 2026.3.1 while it was still an RC; dropping
2026.3.0 as "superseded" broke the store for all stable users from 2026-11-02.
Check `{base}/en/all/{version}.json` for the version NVDA has actually shipped.
The deployed site serves only `/<lang>/all/<major.minor.patch>.json` and
`latest.json`; `ls /var/www/my_webapp/www/en/all` over SSH lists them. Never
probe guessed paths (`stable/`, `2026.1.json`) with curl: five 404s in an hour
trip the VPS fail2ban `nginx-error-rate` jail and ban the caller for 24 hours.

`BACK_COMPAT_TO` rises on the first release of each year. An add-on whose
`lastTestedNVDAVersion` is below it does not merely look stale — NVDA refuses
to load it. That includes this repo's own helper add-on.

## manifest.ini `summary` is the add-on's NAME

It is what NVDA shows as the name, and authors regularly write a description
there. Publishing that verbatim leaves a paragraph where a title belongs and
the real name nowhere — unusable when arrowing a list of names rather than
reading it. `best_display_name()` handles this; `looks_like_prose_name()` uses
grammatical signals and never length alone, because real names are often long.

Catalog feeds are not authoritative about channels either. nvda-addons.ru marks
89% of its links "Dev", so a pre-release label from it is honoured only when the
version string corroborates it.

## Newest release wins; VirusTotal and ClamAV cover what the store did not scan

Since 2026-11-10 `dedupe()` picks the newest version from any source; source
priority only breaks ties. A pin still beats everything, and a Forgejo
release still beats its GitHub sibling whatever version that claims. The
owner chose this: bestmidi carried newer GitHub releases than the published
store or RU copy for 76 add-ons.

`virustotal_scans()` gives every non-store file the same `scanResults` the
official store ships. It looks up the SHA-256; a file VirusTotal has never
seen is submitted by its download URL, so VirusTotal fetches it once itself
(verified: its URL object records our SHA-256). Never upload bytes and never
re-download for a scan. Answers live in `.bundlecache/virusTotal.json`.
A scanned file is never asked about again (owner, 2026-12-01): weekly
re-checks starved voice packs. Calls stay inside the free key's limits (`VT_CALLS_PER_BUILD`,
`VT_DAILY_BUDGET`). `VT_MALICIOUS_BLOCK` or more "malicious" verdicts reject
the file. Publish first, remove if flagged (owner, 2026-11-10): every file
goes out at once and `virustotal_gate()` drops it in the first build with a
flagging verdict; files new to the site are asked about first. Never invent
scan data for an unscanned file, and never treat VirusTotal's all-zero
"still queued" answer as a scan. A pending file is re-asked on a wait that
grows with the age of its first ask (`_vt_pending_wait`: 30 minutes, then
2 hours from 2 hours old, 6 hours from 12 hours, weekly past
`VT_STUCK_SECONDS`); before this backoff (owner, 2026-12-20: VirusTotal must
not rescan the same file over and over) the freshest pending files were
re-asked every build and held every slot for days. The same file listed by
two sources is asked about once per build. A submission still unscanned
after `VT_STUCK_SECONDS` gets one `urls/{id}` lookup (its fetch check is
anchored on the first ask, not on any re-submission, which used to reset it
so the check never fired) checking what VirusTotal fetched; a file it
fetched as other bytes (or not at all) waits `VT_UNREACHABLE_SECONDS` and
its URL is never resubmitted. Most "pending" files were scanned long ago and
just never re-asked (sampled 2026-12-01), so never back off without that proof. A brief hold-until-scanned design was
tried and reverted the same day.

ClamAV also scans add-ons (owner, 2026-12-20): an add-on is virus free when
at least one scanner has cleared it and neither has flagged it; one scanner
is enough, and a flag from either overrides a clearance from the other.
`clamav_addon_scanner()` runs only when `MIRROR_CLAMSCAN` is set (the
refresh env file sets it; the refresh's test step unsets it). It scans only
bytes a build was already downloading for the SHA-256 (the capture inside
`cached_download()`), never a download of its own, and caches the verdict
per SHA-256 in `.bundlecache/clamavAddons.json`, so each distinct file is
scanned once, ever. A body the capture did not hold (over
`MANIFEST_CAPTURE_LIMIT`, or over ClamAV's own ceiling) earns no verdict,
never a "clean". `virustotal_gate()` attaches a cached verdict to its row
as a `clamav` object in the voice shape (`result`, `signatures`,
`database`, `checked`) and drops an `infected` file exactly like a
VirusTotal flag. Official-store rows are never downloaded, so they never
carry the mark; that exception stands, and their scan state stays
VirusTotal's and the store's alone. A ClamAV verdict never removes a file
from the VirusTotal queue (owner, 2026-12-20): both scanners run on
everything, and either one flagging a file removes it.

bestmidi's `download_size_bytes` (`catalog_size`) differing from the cached
size means the author replaced the file under the same URL; the build then
rechecks that URL once per distinct claim. A stale hash is NVDA's "checksum
failed". The key is `VT_API_KEY` in `/etc/nvda-addon-mirror.env` on the
server only.

## First publication: whole release history first, repo creation last

`originalPublicationTime` (helper column "First published", opt-in) is the
oldest release carrying that asset family, read from the release listing the
owner sources already fetch (`GITHUB_RELEASE_PAGE` 100, `FORGEJO_RELEASE_PAGE`
50). A full page may hide older releases, so it publishes nothing rather than
a wrong date. Never page further: the
official store's `submissionTime` is the listed version's date, not the first.
`_needs_release_history()` forces one full listing per cached repo, once.

Two extra proofs are approved (owner, 2026-11-30, issue #110) for rows the
owner listings never dated, applied by `apply_extra_first_publication()`:
a row's own source repository listing (same whole-page standard, fetched
once per repo inside the first-time quota budget and cached in
`public/firstPublicationProofs.json`), and, for rows the official store
won, the earliest date in the published history file — every record there
is an NV Access submission, so the earliest is the first store submission.
A file served from a branch (raw.githubusercontent.com, `.../raw/...`) has
no release: it takes the oldest commit touching its folder
(`_folder_first_commit()`, two requests, once per folder). The folder, not
the file, because version bumps rename the file. Rows still undated after
all that take the repo's `created_at` (owner, 2026-11-30), fetched once per
repo, never for a fork (a fork's date is the fork's). It may predate the
first release, and a monorepo gives every add-on one date; the owner
accepted that. Nothing else counts: no mirror-first-seen dates.

The same source-repo listing carries `download_count` per release file. Rows
the owner listings gave no count take it from there, re-read at most every
`DOWNLOAD_COUNT_REFRESH_SECONDS` (24h) with the stored ETag, and only while
a row needs it. It is the listing JSON, never the file, so authors' counters
are untouched. The RU and nvda.es feeds carry their own `downloads` per link;
`catalog_download_count()` uses it only for files they host, because for a
release file it counts only clicks through that catalog. GitHub keeps no
count for branch files and the traffic API is owner-only, so raw links stay
unknown (checked 2026-11-30).

## Voice packs: downloaded once per version, listed only on their tab

nvda.ru's voices and models (`reject_reason` "voice/...") stay out of the
add-on list (owner, 2026-12-01). `clamav_voice_scans()` downloads each voice
once per version, English first: it hashes the bytes, reads `manifest.ini`,
scans with the server's clamscan, and deletes the file. That is the only voice
download; never add another. It runs in its own systemd worker
(`scripts/systemd/nvda-voice-downloads.service`, `mirror.py
--download-voices`, `CLAMAV_SECONDS_PER_RUN` a run, log
`journalctl -u nvda-voice-downloads`), never inside the build: one large
voice held the 2026-12-01 11:32 build past its next half-hour slot. Downloads
are opt-in through `MIRROR_CLAMSCAN`, which only that unit sets, so tests and
dev runs never download. The build writes `.bundlecache/voiceQueue.json`; the
worker alone writes `.bundlecache/voiceDownloads.json` ({url: record}, saved
after every file), and the build only reads it. A record is keyed to the feed
version, so a new version is fetched once and nothing else ever is (a failed
download retries after `CLAMAV_RETRY_SECONDS`). Builds of 2026-12-01 kept
records as `clam:{url}` in `virusTotal.json`; `load_voice_downloads()` still
reads those. Records from before versions and
manifests were kept get the manifest by `_fill_manifest_by_range()`, once.

`voice_verdict()`: ClamAV clean or VirusTotal clean lists a voice; ClamAV
infected or `VT_MALICIOUS_BLOCK` VirusTotal engines remove it; `incomplete`
(ClamAV limits, or over 4000 MB) waits for VirusTotal. VirusTotal looks up our
SHA-256 and submits the URL when it has never seen the bytes; a voice not
downloaded yet is found by URL (`urls/{id}` gives the fetched SHA-256).
VirusTotal spends only calls left once no add-on file is due. A ClamAV
verdict is never written as `scanResults`: NVDA shows that field as
VirusTotal's. Add-on rows carry their ClamAV verdict in a `clamav` field of
the same shape (see the VirusTotal section above).

Listed voices go to `voices.json`/`voices.html`, and `voice_catalog_rows()`
makes each downloaded one a store row with its real SHA-256 and its
manifest's name, version and API versions. Those rows are NOT in the main
catalog: `write_voice_catalogs()` puts them in `voices/{apiVersion}.json`
for every published API version (one set for all languages), so NVDA
without the helper never lists them. The helper (1.19.1+) wraps NVDA's
`_DataManager._getLatestAddonsDataForVersion` and appends that file to every
catalog NVDA fetches from the mirror, so NVDA caches, installs and
update-checks voices like any add-on; `cacheHash` covers the voice rows.
Publish a voices file for every version the catalog has: a missing one is a
404 per helper fetch, and fail2ban bans after five. A voice never takes an
add-on's ID. The helper treats a row as a voice when its storeSource is
`VOICE_SOURCE_LABEL` or its ID matches `_VOICE_PREFIX` (any source, such as
RHVoice's own GitHub releases; `VOICE_ID` in the helper must stay equal, a
test checks), hides it from Available and Incompatible, lists it on the Voice
packs tab, and drops a voices.json copy with the same link or ID;
Installed and Updatable keep them. `voices.json` rows keep `sha256: ""` for
older helpers, whose tab skips NVDA's checksum only for those links.

Server setup: Debian `clamav` and `clamav-freshclam` (hourly checks).
Mac fallback setup: Homebrew `clamav`; `CLAMSCAN_OPTIONS` in mirror.py turn every
detection on with limits at maximum. No resident clamd (owner, 2026-12-07: it
held about 1 GB of RAM idle for a few scans a week; each clamscan loads the
signatures, about 6 s and 1.6 GB, then exits), so `brew services` stays
stopped for clamav, and `~/Library/LaunchAgents/local.clamav.freshclam.plist` checks hourly.
Signatures older than `CLAMAV_MAX_DB_AGE_SECONDS` scan nothing. freshclam's
`ERROR: NULL X509 store` came from Homebrew's libfreshclam linking Apple's
`/usr/lib/libcurl`, whose default backend is LibreSSL: freshclam's macOS
SSL_CTX hook then called OpenSSL 4 on a LibreSSL handle. The daemon's plist
(`scripts/launchd/local.clamav.freshclam.plist`, copied to
`~/Library/LaunchAgents/`) sets `CURL_SSL_BACKEND=securetransport`, which
refuses that hook, so freshclam skips it and macOS verifies TLS. Run any
manual `freshclam` with that variable too, and never while the daemon runs
(it holds the log lock); test in a temporary `DatabaseDirectory` instead.

## Version history files are their own cache

`public/history/{addonid}.json` feeds the helper's Previous versions dialog
(the helper's own GitHub release fetcher was retired 2026-11-28).
`write_histories()` merges the previous published file with this build's
rows, the candidates' release-listing `history` and the addon-datastore
archive, so deleting `public/` loses only what no source still states.
The archive comes from codeload (no API quota) at most once per
`DOWNLOAD_RECHECK_SECONDS`, with its ETag in `public/historyState.json`.
Release history rides on the owner listings already fetched; a candidate
without `history` forces one full listing, once, like `highest_asset`.
Never fetch bundles or extra API pages for history. Each record's `url` is
only ever downloaded by a user pressing the helper's Download button. Each
record's optional `downloads` is the release listing's own `download_count`
(or the row's `assetDownloadCount` for the current version); never fetch
anything to fill it.

A pin repackages and self-hosts a bundle only when it renames the add-on.
The repack's hash is never written under the author's URL: a catalog row
for that file then published a hash NVDA refused, and losing the URL's
record forced a full download every build (fixed 2026-12-14).
An unrenamed pin keeps the author's URL, so the release counter sees real
installs and the Store shows its count.

## Two add-ons, one manifest name

NVDA keys add-ons by manifest `name`, so two authors' add-ons sharing one
collapse into a single store row and one hides the other. Pin the fork in
`pinned.json` as `{owner}-{name}` with `"fork_policy": "include"` and
`"optional": true`; the original keeps the name. Catalog rows whose download
URL is in a pinned repo are dropped, or they would take the shared name back.
A failed optional pin hides only that fork for one build.

## Do not reformat the data files

Their diffs are reviewed. Reformatting one buries a real change in thousands of
lines, and it has happened twice.

- `nvdaAPIVersions.json` — **tabs**, matching nvaccess/addon-datastore.
- `translations.json` — `indent=2`, insertion order. Never `sort_keys`.

`translations.json` is hand-written and always wins over the generated
`autoTranslations.json`, merged per field. Never overwrite a human correction
with a model's answer. One exception (`_spaced_id_wins()`, owner
2026-12-01): a hand-written summary that is exactly the add-on ID yields to the
generated one when that is only the ID with word breaks; translating
descriptions, the maintainer copied 253 names as bare IDs.

## Add-on Store keyboard navigation

Keep the Search field choice between Search and the add-on list. From that
choice, Shift+Tab reaches Search and Tab reaches the list in one keystroke
each. `_tabThroughStore()` defines both directions because Windows can follow
native window order independently of wx's `MoveAfterInTabOrder()`. For
navigation changes, test both directions with real keys on Windows and
verify that each focus stop has a name NVDA can announce.

## Checks

```
python -W error -m unittest discover -s tests   # what the refresh runs first
python mirror.py --sources ru --limit 6 --skip-download --locales en
```

`tests/test_end_to_end.py` runs `main()` for three builds against a fake internet
and installs every published row through `tests/nvda_contract.py`, a copy of
NVDA's load and install rules that shares no parsing with `mirror.py`. A new
catalog-versus-bundle bug belongs there as a scenario. When NVDA's store code
changes, update the contract from its source.

A test that hardcodes a cache key or a floor will pass for the wrong reason
after a version bump. Derive those from the module instead — see
`_owner_cache_key` and `UNMISTAKABLE_FLOOR` in the tests.

`audit_catalog()` reads its floors back from the build's own `stats.json`, so
it cannot catch a wrong floor — only an inconsistent one. Verify compatibility
changes against NVDA's source, not against the build's own output.

## Translation is the maintainer's job (2026-09-24)

The ONLY translation job is non-English -> English. Never translate English
into other locales.

- **Into locales:** nothing. Non-English locales show the official store's own
  per-language text and author-supplied bundle translations where they exist;
  everything else stays in English. The old machine-translation tier, the
  `translationSeed.json` merge, and the `translationRequests.json` queue were
  removed 2026-09-24 (wrong direction); `translationSeed.json` was deleted.
- **Into English:** `audit_translations.py` finds add-ons publishing
  non-English text; the maintainer adds an English `summary`/`description`
  per add-on ID to `translations.json`. `auto_translate.py` only reports the
  queue now (`collect_work()`) and rebuilds `autoTranslations.json` from the
  existing cache, plus `readable_name()` word breaks for names that are only
  their joined-up ID (add a product to `_JOINED_NAMES` to keep it whole).
  `autoTranslations.json` is generated and untracked (2026-12-01): a tracked
  copy rewritten by every build blocked the refresh's `git pull --ff-only`.
- Never put a provider key back into the refresh script or the code. The old
  `OPENROUTER_API_KEY` secret was deleted.

## Muse cloud check: finish the translation queue

The Muse cloud agent is the maintainer when a gap is left open. Every
scheduled refresh writes the queue into its log, before it touches the
translation-gap issue, so the queue exists even when the API could not open
or update the issue. The refresh itself runs `scripts/muse_translate.py`
first, which fills missing fields through the owner's muse.ai agent and
commits them; it then rebuilds in the same run so the fixes deploy at
once, re-audits, and ends in failure — naming each remaining add-on and
why — while any gap remains, so a refresh never reports success over an
open gap. The manual flow below is the fallback when a gap survives that.

1. Read the queue from the newest run:
   `ssh serrebi@100.65.126.126 'grep TRANSLATION-QUEUE ~/Library/Logs/nvda-addon-mirror.log | tail -40'`.
   Each line after the prefix is one JSON finding: `addonId`, `sourceURL`,
   and `fields` with the full non-English `text`.
   `TRANSLATION-QUEUE-EMPTY` means nothing to do. The open `translation-gap`
   issue shows the same list, truncated.
2. If the server is unreachable, run the auditor directly; it reads the live
   site and needs no server access:
   `python audit_translations.py --json findings.json`.
3. For each `addonId`, add an English `summary` (for `displayName`) and/or
   `description` to `translations.json` under that exact id. A name gets the
   English first and the original after `, AKA ` (`"Descriptor, AKA
   Betimleyici"`). Only add missing fields; never change a field a human
   already wrote. Keep the file's format: `indent=2`, insertion order, real
   UTF-8 characters rather than `\u` escapes, no `sort_keys`.
4. Run `python -W error -m unittest discover -s tests`, commit only
   `translations.json`, and push to main. The next scheduled run rebuilds
   the mirror, and its audit closes the issue on its own.

## Agent skills

### Issue tracker

Issues are tracked in this repo's Forgejo Issues, via the Forgejo API (`tea` CLI). See `docs/agents/issue-tracker.md`.

### Triage labels

Default vocabulary: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
