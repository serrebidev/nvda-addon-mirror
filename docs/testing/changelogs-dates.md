# Previous versions and last updated: manual test guide

Install the candidate add-on, restart NVDA, then open the SerrebiRadio Add-on
Store. These checks use only the Store's normal loaded catalog and the
mirror's history files; they must not download any `.nvda-addon` files.

1. Select an add-on from the official store, such as AI Content Describer,
   and open its context menu with Applications or Shift+F10. Choose
   **Previous versions**. NVDA says "Loading previous versions", then a
   dialog opens. The Versions list starts with the newest version, marked
   "this version" or "installed". Arrowing through it changes the read-only
   Release notes box below. Escape in the notes returns to the list; Escape
   in the list closes the dialog.
2. Repeat with an add-on from a catalog that only states its current version.
   The list shows that version and any the mirror saw in earlier builds. It
   never shows invented versions.
3. Disconnect from the network and choose Previous versions again. NVDA says
   "Could not load previous versions." and no dialog opens.
4. In Sort by column choose **Last updated (ascending)**, then **Last updated
   (descending)**. Entries with a known date change order. Entries without one
   remain at the end in both directions. The Source column still shows the
   source for the same rows and its header stays informational.
5. Choose Previous versions and close the Store before the dialog opens.
   Expected: no late dialog opens. Reopen and request another add-on's
   versions; the dialog shows that add-on.
6. Keep a source subset selected, clear the search and apply both Last updated
   directions. Expected: sorting never brings excluded sources back. With
   browsing memory enabled, reopen and verify both native and date sorts keep
   their own direction.

**Verified by automated tests:** history merging and ordering, the version
markers, a missing history file, unknown-date ordering. **Not checked:** live
NVDA speech, braille, focus, and network behavior.
