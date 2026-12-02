# NVDA Add-on Update Mirror

A self-updating mirror of NVDA add-on catalogs, direct author releases, and
explicitly pinned releases, published in the exact wire format NVDA's built-in Add-on Store
consumes. A scheduled run on the owner's server refreshes it every half
hour and publishes it at https://nvda.serrebiradio.com.

[![Join SerrebiProjects on Telegram](https://img.shields.io/badge/Telegram-SerrebiProjects-2CA5E0?style=for-the-badge&logo=telegram&logoColor=white)](https://t.me/SerrebiProjects)

Sources:

- **[NV Access Add-on Store](https://github.com/nvaccess/addon-datastore)** —
  the official catalog, including its upstream hashes and VirusTotal results.
- **[bestmidi.com/addons/](https://bestmidi.com/addons/)** — the GitHub-discovered
  "bleeding edge" list (`addons.json`).
- **[nvda-addons.ru](https://nvda-addons.ru/)** — the Russian community catalog
  (`get.php?addonslist`, the same JSON its own TiendaNVDA/Store add-ons use),
  which hosts many add-ons that never publish GitHub releases (synthesizers,
  voice packs, localized forks, etc.).
- **[nvda.es](https://nvda.es/)** with
  **[nvda-addons.org](https://nvda-addons.org/)** as failover — these two domains
  serve the same Spanish-community catalog byte for byte. The mirror monitors
  it for original add-on IDs and drops aliases or add-ons already covered by a
  stronger source.
- **[NVDA Japan](https://github.com/nvdajp/nvdajp/releases)** — current stable
  KGS Braille and Japanese Talk releases take precedence over the older
  date-numbered Russian copies when the Japanese release is available.
- **Configured GitHub authors** — release assets from the requested author list
  are accepted only when the filename ends in `.nvda-addon` and the downloaded
  ZIP has a valid root `manifest.ini`. Known add-on repositories are checked on
  every hourly run; a lightweight daily account scan discovers new repos.
  Original repositories are always eligible. A fork is eligible only when its
  numeric release version is strictly newer than its parent repository's
  release; equal, older, missing, or incomparable fork versions are rejected.
  An owner may exclude every fork, for accounts whose forks are
  contribution/PR branches rather than releases.
  Explicitly pinned variants can opt into `fork_policy: include` when they are
  intentionally different products published under separate manifest IDs. The
  four release-bearing Eloquence 64 variants are pinned this way where needed,
  and are published with unique IDs and display names so installing one cannot
  overwrite another.

- **Configured Forgejo authors** — the same release-asset validation as the
  GitHub authors, but against an explicit repository list on the owner's
  Forgejo instance (`forgejoOwners.json`), which serves GitHub-shaped
  release JSON. Public releases need no token. A Forgejo release outranks
  its GitHub sibling: owners who publish on both mean the Forgejo one to
  win. The owner's own add-ons (NVDARemoteAudioClient,
  AppleMusicNVDA, logCollector, signal-desktop-enhancements, and this
  mirror's helper add-on) are scanned here; the GitHub author list keeps
  only third-party authors.

- **Global GitHub search** — once a day the mirror searches GitHub
  repositories for `nvda`, most recently updated first, and queues matches
  that are not already known. A queued repository is catalogued only when
  a release ships a `.nvda-addon` asset, through the same validation as
  author-discovered repositories; checked repositories are remembered by
  their last-updated stamp and are not re-queued until they change.

- **Add-ons published from an author's own website** — some authors distribute
  a `.nvda-addon` from their own site and never appear in a catalog or on
  GitHub, so nothing else in the build can reach them. A `pinned.json` entry
  naming a `url` instead of a `repo` publishes one. The bundle is downloaded,
  validated, and its `manifest.ini` read for version, summary, author and NVDA
  version range exactly as a GitHub pin's is. Re-downloads are avoided by the
  host's own ETag / Last-Modified / length, so a build only refetches when the
  author actually replaces the file. Such an entry is repackaged and rehosted
  **only** when it renames the add-on; an entry whose `addon_id` matches the
  bundle's own manifest name keeps pointing at the author's URL, so their
  download count still sees real installs.

  ```json
  { "url": "https://example.org/myAddon-1.2.nvda-addon", "addon_id": "myAddon" }
  ```

  `summary`, `publisher`, `channel`, `homepage`, `source_url`, `license`,
  `license_url`, `changelog`, `min_nvda_version` and `last_tested_nvda_version`
  are optional and override what the bundle states.

**Questions, bugs, or release news?** Join the [SerrebiProjects Telegram group](https://t.me/SerrebiProjects), the fastest place to get help.

More serrebi projects: [projects.serrebiradio.com](https://projects.serrebiradio.com)

## What it does

1. Fetches every catalog (using nvda-addons.org only if nvda.es fails).
2. Rejects candidates that cannot be safely installed through NVDA's store:
   - no download URL,
   - missing / template add-on id,
   - voice and speech/data packs from the Russian catalog. These go to
     their own list instead; see "Voice packs" below.
   Every source otherwise retains its entries, including free-form version
   strings and any upstream scan metadata. A catalog that states no usable
   version is not trusted over the add-on itself. That covers both a
   free-form string ("unknown", "current") and a degenerate number — nvda.ru
   lists CodeFactoryOnlineTTS as version "0" while its own file is named
   `CodeFactoryOnlineTTS-V.1.1.nvda-addon` — because either one leaves NVDA
   comparing against 0.0.0 and never seeing an update. The real version is
   taken from the download's file name first, which is free, and otherwise
   from `manifest.ini` inside the bundle the next step downloads anyway, so
   no extra request is made and the answer is cached with the hash. A
   recovered version is used only when it is genuinely the higher release.
   Only when nothing states anything numeric is the version represented as
   `0.0.0` in NVDA's required numeric comparison field, with the original
   version text preserved for display.
3. Merges sources case-insensitively by add-on id and channel. Explicitly pinned
   releases win, followed by Forgejo author releases, GitHub author
   releases, the official store, nvda-addons.ru, bestmidi, and
   Spanish-catalog originals. A dev or beta entry
   whose version is the release the stable channel already carries is then
   dropped, so one add-on is listed once. nvda-addons.ru labels most of its
   links "Dev" regardless of what upstream published, which otherwise put the
   same version of ~370 add-ons in the store twice. Versions are compared as
   the numbers NVDA itself compares, so `2026.05.03` and `2026.5.3` count as
   one release.
4. Downloads each remaining `.nvda-addon`, computes its SHA-256 (NVDA enforces
   this checksum on install), and emits the NVDA store schema.
5. Translates each locale's catalog: the official store's own per-language
   view first, then the add-on's bundled `locale/<lang>/manifest.ini`, then
   machine translation for whatever is still English.
6. Writes `cacheHash.json`, `addons.json`, and
   `{lang}/{channel}/{apiVersion}.json` for every NVDA locale, channel, and a
   curated set of recent API versions.
7. Publishes everything to the static site at https://nvda.serrebiradio.com.

> These add-ons are **untested**. bestmidi's disclaimer: *"These add-ons have
> not been tested and this is not an official NVDA add-on repository."* The
> SHA-256 hash still guarantees immutability of what you download, but nothing
> here is audited.

## Using the mirror

The mirror serves **metadata only** — it does not re-host the `.nvda-addon`
files. Each entry's `URL` points at the original host (a GitHub or Forgejo
release, or an `nvda.ru` upload), and NVDA downloads directly from there. The build downloads
uncached files to compute the SHA-256 checksum NVDA enforces on install, then
reuses that result between daily checks. The helper does not crawl packages;
NVDA downloads an add-on when the user installs or updates it.

Point NVDA's Add-on Store at the live mirror:

```
https://nvda.serrebiradio.com
```

Three ways to do this:

1. **Install the helper add-on** — latest build:
   [Download addonStoreMirror 1.21.1](https://git.serrebiradio.com/serrebi/nvda-addon-mirror/releases/download/v1.21.1/addonStoreMirror-1.21.1.nvda-addon).
   It sets `[addonStore] baseServerURL` to the mirror on startup and restores it
   when disabled — the same mechanism
   [nvdacn/NVDAUpdateMirror](https://github.com/nvdacn/NVDAUpdateMirror) uses.
   On Linda, version 1.8.1 also enables the optional Add-on Store on first
   startup, so the mirror has a catalog by default. Turning the store off
   deliberately afterward remains respected. Catalog listings do not imply
   that a Windows add-on supports Linux.
   Version 1.4.0 adds add-on bundles (see below): export your installed
   add-ons as a single shareable file and install a whole bundle at once.
   Version 1.4.4 groups the regular Add-on Store (the mirror) and the official
   NVDA store under Tools > Add-on Store. With "Search while typing" unchecked,
   press Enter in the search field to apply or clear the search.
   The same submenu opens BestMidi, NVDA Add-ons RU, Spanish NVDA add-ons,
   GitHub author releases, Forgejo author releases, Pinned add-ons and NVDA
   Japan independently. Each view has its own verified releases and a **View
   store on web** button. These views use the mirror's English listings.
   **Store settings...** in the submenu opens the Serrebi Add-on Store
   settings panel directly.
   Version 1.4.5 adds more-by-author and more-like-this discovery, a changelog
   history viewer with last-updated sorting, remembered browsing settings and
   configurable source columns, a choice of default store with source-aware
   update checks, and sharing of add-on details.
   Version 1.5.0 adds Store navigation customization and on-demand changelog
   history from a GitHub changelog source you choose.
   Version 1.7.0 lets Available, Updatable and Favourites remove, disable,
   enable or open help for the installed copy, keeps your chosen sort while
   searching, says how many add-ons a search, sort or channel shows, and adds
   a Store settings button (see "Finding your way around the Store" below).
   Version 1.3.7 fixed the store failing to open on recent NVDA alphas.
   Version 1.3.6 adds an optional filter-on-Enter search mode and a
   duplicate-selection warning. Version 1.3.2 retains the NVDA 2027.1 compatibility floor. Version 1.2.1
   corrected the minimum NVDA version to 2025.1 (see
   below) and stopped a failure there from leaving the Add-on Store list
   modified. 1.2.0 added source visibility and source-aware search; 1.1.1
   fixed a crash caused by replacing NVDA's live Add-on Store data manager;
   1.0.0 had a trailing-slash URL bug.

### Add-on bundles

Since 1.4.0 the helper can pack your whole add-on setup into one small
`.nvda-bundle` file and install such a file in one go — a Ninite-style way
to share add-on setups without sending a portable NVDA copy around.

- **Export:** NVDA menu > Tools > Add-on bundles > "Export installed add-ons
  as bundle...". Pick the add-ons, choose "Latest available", "Pin to my
  installed versions", or "Include add-on files", and save the file. The
  first two only contain download links; "Include add-on files" packs the
  installed add-ons into the bundle itself, so a local or unreleased build
  reaches the other person exactly as installed and installs offline.
- **Install:** "Install add-ons from bundle file..." opens a `.nvda-bundle`,
  shows every add-on with its version and download source, and installs the
  ones you check — one restart at the end instead of one per add-on.
  Add-ons you already have at the same version are unchecked automatically;
  check one and you will be asked whether to reinstall it anyway,
  overwriting the installed copy.

Only install bundles from people you trust: a bundle is a list of download
URLs (or, with files included, the add-ons themselves), and the import
dialog shows exactly where each add-on comes from.
Pinned and included entries also carry a SHA-256 checksum that is verified
before installing.

### Finding your way around the Store

- **One keystroke from Search field.** With focus on the **Search field**
  choice, press **Shift+Tab** once to reach **Search** or **Tab** once to
  reach the **add-on list**. Both keys follow the same order in opposite
  directions and skip hidden or disabled controls.
- **Keys.** Alt+S moves to the search field, Alt+F to the "Search field"
  choice, Alt+M to "Sort by column", Alt+N to "Channel" and Alt+U to "Filter
  sources and downloads...". Ctrl+1 to Ctrl+5 pick a tab, in your tab order. Alt+G is
  "Store settings...", next to "Install from external source"; it opens this
  add-on's settings without leaving the Store.
- **Result counts.** After Enter in the search field, a sort choice, or a
  channel change, NVDA says how many add-ons the list shows, such as "12
  add-ons". Available and Updatable say it once their list has loaded.
- **Sorting while searching.** NVDA sorts search results by Relevance. If you
  chose another sort, or set one as the tab's default, the Store keeps it
  while you search and after you clear the search. With NVDA's own Name
  ascending, searching still switches to Relevance.
- **Search by a name fragment.** All text, Title and Add-on ID match partial
  names and IDs, including across spaces and hyphens. For example, `saw`,
  `Vis Aware` and `visawear` find VisAware when it is in the current list.
- **Release file downloads.** Alt+U opens **Filter sources and downloads**.
  Check **While browsing, show only add-ons with download counts** to filter
  the list. Searching temporarily pauses this filter. The sort choices include
  **Release file downloads** in both directions, with unknown values last in
  alphabetical order. You can show the count under **Columns to show**.
  Counts come from each add-on's GitHub or Forgejo release listing, refreshed
  daily, including add-ons the official store and BestMidi list. Files hosted
  by nvda.ru or nvda.es use that catalog's own download counter. Files linked
  straight from a GitHub branch (raw links) have no count: GitHub does not
  count them.
- **Exclude add-ons with unknown sort value.** A checkbox on its own row under
  the filters, unchecked by default. When checked, add-ons with no
  value for the current sort leave the list: no download count when sorting by
  Release file downloads, no date when sorting by First published or Last
  updated. Sorting by Name or Relevance hides nothing. Not every catalog
  supplies every value, so this keeps a sorted list to the add-ons it can rank.
  First published is the first release proven by the repository's listing.
  For a raw link it is the first commit in the add-on's folder. Otherwise it
  is the repository's creation date, except for forks.
- **Filter by first published, Filter by last updated.** Two checkboxes before
  Search. Checking one shows a "from" and a "to" field after it. Type a year
  (2026) or a year and month (2026/03) and press Enter or leave the field; the
  number of add-ons is spoken. "To" includes the whole year or month, and an
  empty field sets no limit. With both checked an add-on must match both.
  Add-ons without a known date for a checked filter are hidden. To see the most
  downloaded add-ons first published in 2026, sort by Release file downloads
  descending and type 2026 in both Published fields.
- **Copy name and sort.** In the add-on list, press Ctrl+Shift+C or choose
  **Copy name and sort information** from the context menu. It copies the
  name and the value the list is sorted by, one tab-separated line per
  selected add-on: sorted by Release file downloads it copies name and
  download count, sorted by Last updated name and that date, and sorted by
  Name just the name. Shift+Down and other multi-selections are honoured.
  Check extra fields, such as Version, Author, Download link, Homepage or
  Source code, under "Copy name and sort" in the settings and they are
  copied too; a field already copied as the sort value is not repeated.
- **Review columns.** In the add-on list, press Ctrl+Shift+Space or choose
  **Review columns** from the context menu. Left and Right Arrow read adjacent
  columns. Up and Down Arrow read the same column in other rows. Press Escape
  to return to normal list navigation. Reviewing cells preserves your selection.
- **Remembered searches.** NVDA menu > Preferences > Settings > Serrebi
  Add-on Store > "Browsing memory" decides what the Store remembers: "Always
  use defaults" forgets the search, sort and channel on every tab change;
  "Shared across tabs" keeps one search, sort and channel for every tab;
  "Separate for each tab" keeps them per tab. "Remember browsing across
  restarts" keeps them after NVDA restarts. A default sort or channel set
  under "Store tabs and defaults..." always wins over a remembered one.
- **Acting on the installed copy from any tab.** When the selected add-on is
  installed, the actions menu on Available, Updatable and Favourites offers
  what Installed would: "Remove installed version", "Disable installed
  version", "Enable installed version" and "Help for installed version".
  Selecting several add-ons offers the same for all of them. Each appears
  only where NVDA does not already offer its own Remove, Disable, Enable or
  Help for that row.
- **Previous versions.** The actions menu has "Previous versions" next to
  NVDA's own "What's new". It lists every version the mirror knows of, newest
  first, with its date, channel and, where the release listing counts it,
  how many times that version's file was downloaded, and shows the release
  notes of the one
  you select. The installed version and the one the Store offers are marked.
  The list comes from the mirror's `history/{addonid}.json` (see "Version
  history" below), so it needs no GitHub access and works for every source.
  "Download this version" saves the selected version's file to the download
  folder (Downloads unless set in "Add-on list keys"), without installing it.
- **Documentation before installing.** "Documentation" in the actions menu
  shows the README of the add-on's source repository (GitHub, Codeberg or
  git.serrebiradio.com) in a browseable window. It reads the raw file, so it
  needs no GitHub API quota. NVDA's own "Help" still opens the installed
  copy's bundled documentation.
- **Optional keys in the add-on list.** All off until you check them in the
  settings group "Add-on list keys":
  - The number keys 1 to 0 read one detail of the selected add-on: name,
    description, status, version (both versions on Updatable), channel,
    author or publisher, last updated, install date, minimum and last tested
    NVDA version. Minus reads the whole Other details box, even when it is
    hidden.
  - Left and Right Arrow switch tabs without leaving the list. They stop at
    the first and last tab unless "Wrap around" is checked.
  - F1 reads the description, Shift+F1 the "What's new" notes; press twice
    to copy. F2 downloads the add-on file to a folder you choose (Downloads
    if empty), F3 copies its download link, F4 opens that folder. F5 says the
    version, twice the minimum and last tested NVDA versions, three times
    copies all of it. F6 copies the homepage and F7 the source page; press
    twice to open them. Alt+1, Alt+2 and Alt+3 move to the search field, the
    list and the details.
- **Hiding parts of the Store.** The settings group "Add-on Store boxes"
  lists Sort by column, Channel, Enabled/disabled, Include incompatible
  add-ons, Search, Description and Other details, all shown at first.
  Uncheck one and the Store hides it, so Tab skips it; hiding Search also
  clears it. "Show and hide boxes from the add-on list's context menu" adds
  the same switches, and "Wrap around tabs", to the list's context menu.
- **Hiding tabs.** In "Store tabs and defaults...", the tab list is a
  checklist: uncheck a tab to hide it. One tab always stays shown. When NVDA
  asks for a hidden tab, for example after an update notice, the Store opens
  on the first shown one.
- **Shorter speech in the list.** "Columns to show, in announcement order"
  decides what NVDA says for each add-on. Besides NVDA's own columns it offers
  Source, First published and Disabled, which says "Disabled" only for a
  disabled add-on. For example Name, Installed version, Author, Install date
  and Disabled speak only what you need while arrowing through Installed.

2. **Edit `nvda.ini`** manually:
   ```ini
   [addonStore]
   baseServerURL = https://nvda.serrebiradio.com
   ```
   then restart NVDA.
3. **Use NVDA's built-in mirror setting** — NVDA menu > Preferences > Settings >
   Add-on Store > Mirror server > Change..., paste
   `https://nvda.serrebiradio.com`, then OK. Available since
   NVDA 2025.1; it writes the same `[addonStore] baseServerURL` key as the two
   options above, so it works exactly as well as they do — it just won't
   restore the official URL for you when you want to stop using the mirror,
   and it doesn't add the helper add-on's Source column / source-aware search.

## Browsing what was rejected

The site publishes [rejected.html](https://nvda.serrebiradio.com/rejected.html)
— every candidate excluded while building the mirror, grouped by reason
(voice/data packs skipped, no download URL, …), with an
in-page filter. The same data is available as JSON at `rejected.json`.

## Voice packs

nvda-addons.ru publishes about 1,400 voices and speech models (NeuralVoices,
RHVoice, Vocalizer, Silero and Vosk) as separate add-ons. They stay out of
the add-on list, which they would bury. Each build writes them, with English
names, to [`voices.html`](https://nvda.serrebiradio.com/voices.html) and
`voices.json`, linking to nvda.ru's own files.

A separate worker on the build Mac downloads each voice once per version: it
hashes the file, reads its manifest, scans it with ClamAV (every detection
on, current signatures), and deletes it. A voice is listed once ClamAV or
VirusTotal has scanned it clean, and removed when either one flags it.
VirusTotal's result is added when it arrives.

A downloaded voice also becomes a store row with its real SHA-256, published
in `voices/{apiVersion}.json` rather than the main catalog, so NVDA without
the helper never lists voices. The helper adds those rows to the catalog
NVDA fetches, so NVDA installs and updates voices like any add-on: an
installed voice shows under Updatable add-ons and in NVDA's update
notifications. The helper lists voices only on its **Voice packs** tab,
never under Available or Incompatible add-ons. The tab is an ordinary add-on list: the same details
pane, search, filters and **Install** action as Available add-ons. Voices
not downloaded yet come from `voices.json`, which has no SHA-256, so the
helper skips NVDA's checksum only for those links.

## Version history

Each published add-on also gets `history/{addonid}.json` (the ID in lower
case): its versions, newest first, each with `version`, `channel`, `date`
(milliseconds, 0 when unknown), `changelog` and `url` (that version's file,
empty when unknown). The helper's "Previous
versions" dialog reads it. Three sources fill it:

- NV Access's [addon-datastore](https://github.com/nvaccess/addon-datastore)
  keeps every version it ever accepted. The build downloads that repository's
  archive from GitHub's code host at most once a day, and only when its ETag
  changed.
- Author release listings (GitHub and Forgejo) already fetched for the
  author sources carry every release's notes.
- Every build adds the versions it publishes. The previous file is merged
  in, so catalogs that only ever state their current version still build a
  history over time.

`historyState.json` beside the folder holds the archive's ETag and last
check.

## Browsing the catalog on the web

The site publishes [store.html](https://nvda.serrebiradio.com/store.html) —
every mirrored add-on in a searchable table with download links, built from
`addons.json` in the browser, so the whole store is visible without NVDA.

## Repo layout

- `mirror.py` — the whole pipeline (stdlib only, Python 3.11+).
- `audit_translations.py` — reports add-ons still published in a language
  other than English (see below).
- `scripts/mirror-cron-mac.sh` — scheduled refresh (on the hour and half
  hour on the owner's Mac, via launchd from `scripts/launchd/`), deploying
  `public/` to the server's web root over SSH. `scripts/mirror-cron.sh` is
  the server's own refresh, kept as a fallback with its timer disabled.
  There is no CI workflow: one machine is the only build host. Do not add a
  GitHub or Forgejo Actions schedule beside it; a second builder would poll
  every add-on author twice.
  Each build audits its own catalog for untranslated add-ons and manages the
  `translation-gap` issue (see below).
- `helper/` — source of the `addonStoreMirror` helper add-on; `build_helper.py`
  packs it into `dist/`.
- `public/` — generated site (synced to the web root by the scheduled run).

## Server setup

The site runs on the owner's YunoHost server. One-time setup, as root:

```sh
yunohost domain add nvda.serrebiradio.com
yunohost app install my_webapp --args "domain=nvda.serrebiradio.com&path=/&is_public=1&with_sftp=0"
yunohost domain cert install nvda.serrebiradio.com --no-checks
git clone https://git.serrebiradio.com/serrebi/nvda-addon-mirror.git /opt/nvda-addon-mirror
```

Install `scripts/mirror-locale-fallback.conf` in
`/etc/nginx/conf.d/nvda.serrebiradio.com.d/my_webapp.d/`. Adjust its `root`
if the app uses a different web root, then run `nginx -t && systemctl reload nginx`.
Regional requests such as `nl_NL` use the exact catalog if it exists, then
the base language, then English. Each lookup keeps the requested channel
and NVDA API version.

Then point the refresh at the app's web root
(`/var/www/my_webapp__<n>/www`) via `MIRROR_WEBROOT`, store a Forgejo token
with issue scope at `/root/.config/nvda-addon-mirror/forgejo-token` (mode
0600) for the translation-gap sync, a token with repository write scope at
`/root/.config/nvda-addon-mirror/forgejo-push-token` (mode 0600) so the
muse.ai translation fill can commit, and install the timer:

```sh
cp /opt/nvda-addon-mirror/scripts/systemd/nvda-mirror-refresh.* /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now nvda-mirror-refresh.timer
```

GitHub API access reuses the host's existing `gh` OAuth token
(`/root/.config/gh/hosts.yml`), or `GITHUB_TOKEN=` in
`/etc/nvda-addon-mirror.env`; any GitHub account's token works, it only
raises the read quota. Without one the build runs on 60 requests an hour:
GitHub authors and pins it cannot re-check keep their last verified release,
and when the full build still fails the run publishes without the
`github_owner` source. Forgejo needs no token for public releases.
The server refresh logs to `/var/log/nvda-addon-mirror.log`; the Mac
refresh logs to `~/Library/Logs/nvda-addon-mirror.log`.

## Add-on names

`manifest.ini`'s `summary` is the field NVDA shows as an add-on's **name**, and
some authors write a description there instead. Published verbatim that leaves
a paragraph where a title belongs and the real name nowhere at all — unusable
when you are arrowing a list of names rather than reading it.

`looks_like_prose_name()` flags a display name that reads as a sentence, using
grammatical signals (a relative clause, second-person address, a description
opener, a sentence-ending period) rather than length alone — real names are
often long, like "Acapela TTS Voices for NVDA Engines" or "BOA: Better Office
Accessibility", and must not be touched.

When one is flagged, `best_display_name()` takes the first usable name from:
the catalog's own summary, the add-on's `manifest.ini` summary (read from bytes
already streamed for the SHA-256, so it costs no extra request), the name a
"Name: tagline" summary opens with, then the add-on id made readable. It never
gives up and republishes the sentence: a reconstructed title still beats a
paragraph in a list of names.

This corrected 65 names, including 8 in `translations.json` where the English
overlay had a description in its `summary` field.

### Names that are not in English

An add-on called "Gestor de BIOS y UEFI Accesible" tells an English-speaking
user nothing about what it does, but dropping its own name would stop them
recognising it from its documentation or from anywhere it is discussed. Both
are published, English first:

    Accessible BIOS and UEFI Manager, AKA Gestor de BIOS y UEFI Accesible
    System Monitor, AKA Monitor del Sistema

The English half comes from `translations.json`; the original is the add-on's
own `manifest.ini` summary. `looks_non_english_name()` decides whether there is
a pair to show at all, and errs towards no — a false positive appends a
redundant "AKA" to a name that never needed one. Nothing is appended when the
original is the same name plus a subtitle in its own language ("SoundTub" and
"SoundTub - download acessível de áudio e vídeo" are one name), nor when no
English name has been supplied yet.

## Translations

Every locale used to be a byte-identical copy of the English catalog. Each one
is now translated, best source first:

1. **The official store's own per-language view.** NV Access publishes
   `{lang}/all/latest.json` with author-supplied translations — 208 French,
   176 German and 57 Japanese descriptions differ from the English. Fetched
   with an `ETag`, so an unchanged language costs a 304 rather than 1.7 MB.
   Matching is keyed by `(addonId, channel)`, because the store lists one row
   per channel and keying on the id alone lets a dev row take a stable row's
   wording.
2. **The add-on's own `locale/<lang>/manifest.ini`.** This is where NVDA's
   `addonHandler` reads a translated summary and description, so it is the
   author's own text. Read out of bytes already being streamed for the SHA-256,
   which costs no extra request. Coverage fills in over a day as the ordinary
   recheck TTLs expire — harvesting never forces a re-download.

Anything with no translation at either tier keeps its English string — a gap is
never worse than the previous behaviour. There is no machine-translation tier:
the only translation job is non-English into English, maintained by hand in
`translations.json` (see `auto_translate.py`). `--no-translate` publishes
English everywhere and skips the per-language fetches.

Locale fallback follows NVDA's own: `pt_BR` uses a `pt` translation when there
is no `pt_BR` one.

## Translating into English

`translations.json` is hand-maintained and decays: every new Spanish, Russian,
Turkish, French, Portuguese, German or Chinese add-on reaches the store
untranslated until somebody notices. `audit_translations.py` finds those; the
maintainer closes them by adding an English `summary` and `description` for
each add-on ID to `translations.json`. There is no machine-translation
provider any more — translation is the maintainer's job.

`auto_translate.py` runs after each build and reports the queue: what is still
not English, for the maintainer to handle. It also rebuilds
`autoTranslations.json` — a generated overlay published with the site and
read by the next build, never committed — from the cache of answers already
given. It also gives a name that is only its joined-up add-on ID word breaks
("2FAGenerator" becomes "2FA Generator"), keeping known product names such as
YouTube or RHVoice whole.
`translations.json` is merged **over** it per field, so a hand-written
correction is never overwritten, and correcting only a summary does not
discard a generated description.

Each add-on is translated once. The build writes `autoTranslationSources.json`,
the text each add-on had before the generated overlay replaced it, and
`auto_translate.py` judges that original rather than the English already in
`addons.json`. Answers are cached by source text, so only a new add-on or one
whose text changed needs attention.

It also settles a question no pattern here can: the overlay has 480 names
ending in a parenthetical, and they are not all the same thing.
`Betimleyici (Descriptor)` glosses a Turkish *name* and becomes
`Descriptor, AKA Betimleyici`; `DECtalk (DECtalk speech synthesizer)` describes
what the add-on *does* and becomes just `DECtalk`. Telling those apart needs to
know that "Betimleyici" is Turkish while "ClipboardEnhancement" is English.

Guards, because the model is not trusted blindly:

- An answer whose `AKA` half is not verbatim in the input is discarded. A
  tidied original (respaced, camel-cased, a hyphen dropped) matches nothing the
  user could have seen elsewhere, so the add-on keeps the text it has.
- A batch that comes back short or reordered is discarded whole, never
  partially applied - one add-on's text must never land on another's name.
- A provider failure, a missing key or an exhausted budget all leave the
  catalog exactly as it was. It never blocks a deployment.

Reasoning effort is `low`: it spends zero reasoning tokens and answers
identically for translation, measured 5.5x cheaper than `medium`. Batched, the
whole 487-string backlog cost $0.10.

## Keeping the English overlay complete

Many add-ons ship only Spanish, Russian, Turkish, French, Portuguese, German or
Chinese metadata. `translations.json` overlays English `summary`, `description`,
`author` and `changelog` text onto them, keyed by add-on id. The catalogs keep
growing, so the overlay decays unless somebody notices the new arrivals.

`audit_translations.py` finds them. It reads the **published** `addons.json`
rather than the overlay, because a non-English field that survives into the
output is a real gap no matter what the overlay claims — a key whose spelling
drifted from the add-on id looks present and does nothing:

```sh
python audit_translations.py                        # audit the live mirror
python audit_translations.py --addons public/addons.json --json gaps.json
```

It exits `0` when nothing needs translating and `1` when it found candidates,
so a scheduled job can branch on it. Detection combines a Unicode-script test
(reusing `mirror`'s own), per-language function words, lowercase accented words,
and — when `langdetect` happens to be installed — a statistical check on longer
text. It is biased towards precision: a very short Latin-script product name
carries too little signal to separate from English, so a few of those are
missed, but every description long enough to read as prose is caught.

The scheduled refresh runs the auditor against the freshly built catalog
and manages the `translation-gap` issue (`translation_issue.py sync` creates
the issue on new findings, edits it only when its content changed, and closes
it once the audit passes). New untranslated add-ons therefore surface within
a run of their first build, and translating them in `translations.json`
closes the issue on the next run — no manual issue management. The
audit is report-only: it never blocks the mirror's deployment.

## Running locally

```sh
python mirror.py --out public              # full build (all sources)
python mirror.py --sources ru --limit 6 --skip-download --locales en   # fast smoke test
python mirror.py --sources official --locales en,fr,ja --skip-download  # check translations
python mirror.py --no-translate                                       # English everywhere
```

The mirror writes real files rather than symlinks so the output deploys to
any static host unchanged.

## Notes and trade-offs

- **File layout**: NVDA requests `{base}/{lang}/{channel}/{apiVersion}.json`.
  The `apiVersion` is the *running NVDA's own* add-on API version (e.g.
  `2026.2.0`), so the mirror must emit a file for every released NVDA version
  still in use or those users get a 404 and an empty "compatible" list — NVDA
  has no fallback to another version or to English.
  - **Old NVDA support has a hard floor of NVDA 2025.1.** The Add-on Store
    client shipped earlier, in NVDA 2023.2, and 2023.2–2024.4 do fetch
    `{lang}/{channel}/{version}.json` — but from a hardcoded address:
    `addonStore.network.BASE_URL = "https://nvaccess.org/addonStore"`, with no
    setting to change it. The `[addonStore] baseServerURL` key this mirror
    depends on was added in **2025.1**, where `_getBaseURL()` first consults it.
    So no mirror of this kind can serve any NVDA older than 2025.1, and NVDA
    2018–2022 has no Add-on Store at all. The mirror publishes no endpoint
    below `2025.1.0`: files for older API versions could never be requested by
    any NVDA ever released, and they were about a third of the deployed site.
  - The mirror writes **real copies** for every locale, so the output
    deploys to any static host unchanged.
    Every build reads NV Access's live `addon-datastore` metadata; the bundled
    `nvdaAPIVersions.json` is the offline fallback and also supplies each
    version's `BACK_COMPAT_TO`.
  - **Which API versions are published.** Every API version since 2025.1,
    patches included. NVDA requests its exact version and has no fallback, so
    a missing file is an empty Add-on Store. Each version costs one filtered
    copy of the catalog per locale, around 120 MB across all locales; the site
    is on its own server, so there is no size budget. `--api-version-years N`
    can still limit a build to every version from the newest N NVDA years plus
    the newest version of each older year; the build then logs every version
    it does not serve.
- **Version sanitization**: many non-GitHub add-ons use versions NVDA's
  `MajorMinorPatch` can't natively hold (`4.1.1009.12`, `2023.12.10.06.44.50`,
  `v20`, `1.0-beta`). The mirror keeps the first up-to-three integer runs and
  pads with `0`; `addonVersionName` keeps the original string for display.
- **Bandwidth + hashes**: the combined catalogs are large, so the first run
  downloads each unhashed package once. `hashcache.json` stores the SHA-256,
  version, size, HTTP validators, and the next permitted check time. Unchanged
  versions make no package requests for 24 hours, then use a conditional GET.
  HTTP 304 keeps the existing hash; a full response is hashed once. Hosts without
  validators may require one download per day. New catalog versions bypass the
  daily interval; same-version replacements are detected at the next daily check.
  Failed downloads wait six hours before retrying. Existing legacy hashes seed
  the daily interval without a bulk download during migration. `--no-head-check`
  explicitly forces downloads and bypasses these protections.
  The scheduled run keeps its build caches on disk, so they survive even
  after build/publication failures.
  Pinned bundles are cached by release asset identity and update time, so
  repackaging also avoids downloading unchanged assets on each run.
  `githubOwnerCache.json` stores validated manifests, repository discovery, and
  conditional GitHub release ETags so unchanged hourly checks normally use
  quota-free HTTP 304 responses. A repository that still hits the API rate
  limit reuses its last verified release state until the next run re-checks it;
  only a rate-limited repository with no verified state yet blocks publication.
- **No vetting**: neither source is audited. bestmidi's disclaimer applies
  ("not tested, not an official repository"); nvda-addons.ru carries the same
  caveat. The SHA-256 hash guarantees immutability of what is downloaded, not
  safety.

## Credits

See [CREDITS.md](CREDITS.md) for where the ideas behind this project came from, and the third-party projects it builds on.
