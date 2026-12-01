import json
import os
import tempfile
import unittest
from unittest import mock

import mirror


def release(published, tag, asset="demo-1.0.nvda-addon"):
    return {
        "published_at": published,
        "html_url": f"https://github.com/owner/demo/releases/tag/{tag}",
        "tag_name": tag,
        "assets": [{"name": asset}],
    }


class SourceRepoTests(unittest.TestCase):
    def test_github_and_forgejo_urls(self):
        self.assertEqual(
            ("github", "owner/demo"),
            mirror._source_repo("https://github.com/owner/demo"))
        self.assertEqual(
            ("github", "owner/demo"),
            mirror._source_repo("https://github.com/owner/demo.git"))
        self.assertEqual(
            ("forgejo", "serrebi/demo"),
            mirror._source_repo("https://git.serrebiradio.com/serrebi/demo"))

    def test_non_repo_urls(self):
        self.assertIsNone(mirror._source_repo("https://example.com/demo"))
        self.assertIsNone(mirror._source_repo("https://github.com/owner"))
        self.assertIsNone(mirror._source_repo(""))


class RepoFirstReleaseTests(unittest.TestCase):
    def test_short_listing_proves_the_oldest_release(self):
        releases = [
            release("2023-05-01T00:00:00Z", "v2"),
            release("2021-03-04T00:00:00Z", "v1"),
        ]
        with mock.patch.object(mirror, "_github_json_conditional",
                               return_value=(releases, '"e"', False)):
            proof = mirror._repo_first_release("github", "owner/demo")
        self.assertEqual(
            (mirror.parse_iso8601_to_ms("2021-03-04T00:00:00Z"),
             "https://github.com/owner/demo/releases/tag/v1"),
            proof)

    def test_full_page_proves_nothing(self):
        releases = [
            release("2021-03-04T00:00:00Z", f"v{i}") for i in range(100)
        ]
        with mock.patch.object(mirror, "_github_json_conditional",
                               return_value=(releases, '"e"', False)):
            self.assertIsNone(mirror._repo_first_release("github", "owner/demo"))


class ApplyExtraProofTests(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.TemporaryDirectory()
        self.addCleanup(self.out.cleanup)

    def entry(self, **kw):
        base = {"name": "demo", "source": "ru", "source_url": ""}
        base.update(kw)
        return base

    def test_store_row_dated_from_published_history(self):
        history_dir = os.path.join(self.out.name, mirror.HISTORY_DIR)
        os.makedirs(history_dir)
        records = [
            {"version": "2.0", "channel": "stable", "date": 1700000000000,
             "changelog": "", "url": "https://example.com/demo-2.0.nvda-addon"},
            {"version": "1.0", "channel": "stable", "date": 1600000000000,
             "changelog": "", "url": "https://example.com/demo-1.0.nvda-addon"},
        ]
        with open(os.path.join(history_dir, "demo.json"), "w",
                  encoding="utf-8") as f:
            json.dump(records, f)
        entry = self.entry(source="official")
        mirror.apply_extra_first_publication([entry], self.out.name, now=100)
        self.assertEqual(1600000000000, entry["first_published_ms"])
        self.assertEqual("https://example.com/demo-1.0.nvda-addon",
                         entry["first_published_url"])

    def run_apply(self, entries, now, listing=None, creation=None):
        listing = listing if listing is not None else {"counts": {}}
        with mock.patch.object(mirror, "_repo_listing",
                               return_value=listing) as fetch,                 mock.patch.object(mirror, "_repo_creation",
                                  return_value=creation) as created,                 mock.patch.object(mirror, "_github_first_time_budget",
                                  return_value=10):
            mirror.apply_extra_first_publication(entries, self.out.name, now=now)
        return fetch.call_count, created.call_count

    def test_repo_proof_fetched_once_and_cached(self):
        listing = {"counts": {}, "ms": 1500000000000,
                   "url": "https://github.com/owner/demo/releases/tag/v1"}
        entry = self.entry(source_url="https://github.com/owner/demo")
        self.assertEqual((1, 0), self.run_apply([entry], 100, listing))
        again = self.entry(source_url="https://github.com/owner/demo")
        self.assertEqual((0, 0), self.run_apply([again], 200, listing))
        self.assertEqual(1500000000000, again["first_published_ms"])

    def test_negative_proof_falls_back_to_creation_once(self):
        creation = (1400000000000, "https://github.com/owner/demo", False)
        entry = self.entry(source_url="https://github.com/owner/demo")
        self.assertEqual((1, 1), self.run_apply([entry], 100, creation=creation))
        self.assertEqual(1400000000000, entry["first_published_ms"])
        self.assertEqual("https://github.com/owner/demo", entry["first_published_url"])
        again = self.entry(source_url="https://github.com/owner/demo")
        self.assertEqual((0, 0), self.run_apply([again], 200, creation=creation))
        self.assertEqual(1400000000000, again["first_published_ms"])

    def test_fork_creation_date_is_not_publication(self):
        creation = (1400000000000, "https://github.com/owner/demo", True)
        entry = self.entry(source_url="https://github.com/owner/demo")
        self.run_apply([entry], 100, creation=creation)
        self.assertNotIn("first_published_ms", entry)
        self.assertEqual((0, 0), self.run_apply([entry], 200, creation=creation))

    def test_download_count_filled_and_refreshed_daily(self):
        url = "https://github.com/owner/demo/releases/download/v1/demo-1.0.nvda-addon"
        listing = {"counts": {url: 7}, "ms": 1, "url": "https://github.com/owner/demo/releases/tag/v1"}
        entry = self.entry(source="official", download_url=url,
                           first_published_ms=5, first_published_url="https://example.com/x")
        self.assertEqual((1, 0), self.run_apply([entry], 100, listing))
        self.assertEqual(7, entry["asset_download_count"])
        self.assertEqual(5, entry["first_published_ms"])
        fresh = dict(entry, asset_download_count=None)
        self.assertEqual((0, 0), self.run_apply([fresh], 100 + 3600, listing))
        self.assertEqual(7, fresh["asset_download_count"])
        listing["counts"][url] = 9
        later = dict(entry, asset_download_count=None)
        day = mirror.DOWNLOAD_COUNT_REFRESH_SECONDS
        self.assertEqual((1, 0), self.run_apply([later], 100 + day + 1, listing))
        self.assertEqual(9, later["asset_download_count"])

    def test_unchanged_listing_keeps_cached_counts(self):
        url = "https://github.com/owner/demo/releases/download/v1/demo-1.0.nvda-addon"
        entry = self.entry(download_url=url, first_published_ms=5,
                           first_published_url="https://example.com/x")
        self.run_apply([entry], 100, {"counts": {url: 7}, "etag": '"a"'})
        later = dict(entry, asset_download_count=None)
        day = mirror.DOWNLOAD_COUNT_REFRESH_SECONDS
        self.assertEqual((1, 0), self.run_apply([later], 100 + day + 1, {"unchanged": True}))
        self.assertEqual(7, later["asset_download_count"])

    def test_owner_count_is_kept(self):
        url = "https://github.com/owner/demo/releases/download/v1/demo-1.0.nvda-addon"
        entry = self.entry(download_url=url, asset_download_count=3,
                           first_published_ms=5, first_published_url="https://example.com/x")
        self.assertEqual((0, 0), self.run_apply([entry], 100, {"counts": {url: 7}}))
        self.assertEqual(3, entry["asset_download_count"])

    def test_listing_reads_counts(self):
        releases = [dict(release("2021-03-04T00:00:00Z", "v1"), assets=[{
            "name": "demo-1.0.nvda-addon", "download_count": 12,
            "browser_download_url": "https://github.com/owner/demo/releases/download/v1/demo-1.0.nvda-addon",
        }])]
        with mock.patch.object(mirror, "_github_json_conditional",
                               return_value=(releases, '"e"', False)):
            listing = mirror._repo_listing("github", "owner/demo")
        self.assertEqual({
            "https://github.com/owner/demo/releases/download/v1/demo-1.0.nvda-addon": 12,
            "https://github.com/owner/demo/releases/latest/download/demo-1.0.nvda-addon": 12,
        }, listing["counts"])
        self.assertEqual(mirror.parse_iso8601_to_ms("2021-03-04T00:00:00Z"), listing["ms"])

    def test_count_matches_case_and_latest_alias(self):
        url = "https://github.com/owner/demo/releases/latest/download/demo-1.0.nvda-addon"
        entry = self.entry(download_url=url.replace("owner/demo", "Owner/Demo"),
                           first_published_ms=5, first_published_url="https://example.com/x")
        self.run_apply([entry], 100, {"counts": {url: 4}})
        self.assertEqual(4, entry["asset_download_count"])

    def test_raw_file_dated_by_its_folder_first_commit(self):
        url = "https://raw.githubusercontent.com/owner/mono/master/vlc/vlc-2.1.nvda-addon"
        proof = (1300000000000, "https://github.com/owner/mono/commit/abc")
        rows = [self.entry(download_url=url, source_url="https://github.com/owner/mono")]
        with mock.patch.object(mirror, "_folder_first_commit", return_value=proof) as commit:
            self.assertEqual((0, 0), self.run_apply(rows, 100))
            again = [self.entry(download_url=url, source_url="https://github.com/owner/mono")]
            self.run_apply(again, 200)
        commit.assert_called_once_with("owner/mono", "vlc")
        self.assertEqual(1300000000000, again[0]["first_published_ms"])
        self.assertEqual("https://github.com/owner/mono/commit/abc", again[0]["first_published_url"])

    def test_raw_file_folder(self):
        self.assertEqual(("o/r", "vlc"), mirror._raw_file_folder(
            "https://raw.githubusercontent.com/o/r/master/vlc/a.nvda-addon"))
        self.assertEqual(("o/r", ""), mirror._raw_file_folder(
            "https://raw.githubusercontent.com/o/r/refs/heads/main/a.nvda-addon"))
        self.assertEqual(("o/r", "dist"), mirror._raw_file_folder(
            "https://github.com/o/r/raw/main/dist/a.nvda-addon"))
        self.assertIsNone(mirror._raw_file_folder(
            "https://github.com/o/r/releases/download/v1/a.nvda-addon"))

    def test_catalog_count_only_for_files_it_hosts(self):
        self.assertEqual(147, mirror.catalog_download_count(
            {"link": "https://nvda.ru/uploads/addons/a.nvda-addon", "downloads": "147"}))
        self.assertEqual(9, mirror.catalog_download_count(
            {"link": "https://nvda.es/files/a.nvda-addon", "downloads": 9}))
        self.assertIsNone(mirror.catalog_download_count(
            {"link": "https://github.com/o/r/releases/download/v1/a.nvda-addon", "downloads": 9}))
        self.assertIsNone(mirror.catalog_download_count(
            {"link": "https://nvda.ru/a.nvda-addon", "downloads": ""}))

    def test_dated_entry_untouched(self):
        entry = self.entry(source="official", first_published_ms=1,
                           first_published_url="https://example.com/x")
        mirror.apply_extra_first_publication([entry], self.out.name, now=100)
        self.assertEqual(1, entry["first_published_ms"])


if __name__ == "__main__":
    unittest.main()
