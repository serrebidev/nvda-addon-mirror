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
        with mock.patch.object(mirror, "_github_json", return_value=releases):
            proof = mirror._repo_first_release("github", "owner/demo")
        self.assertEqual(
            (mirror.parse_iso8601_to_ms("2021-03-04T00:00:00Z"),
             "https://github.com/owner/demo/releases/tag/v1"),
            proof)

    def test_full_page_proves_nothing(self):
        releases = [
            release("2021-03-04T00:00:00Z", f"v{i}") for i in range(100)
        ]
        with mock.patch.object(mirror, "_github_json", return_value=releases):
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

    def test_repo_proof_fetched_once_and_cached(self):
        entry = self.entry(source_url="https://github.com/owner/demo")
        proof = (1500000000000, "https://github.com/owner/demo/releases/tag/v1")
        with mock.patch.object(mirror, "_repo_first_release",
                               return_value=proof) as fetch, \
                mock.patch.object(mirror, "_github_first_time_budget",
                                  return_value=10):
            mirror.apply_extra_first_publication([entry], self.out.name, now=100)
            again = self.entry(source_url="https://github.com/owner/demo")
            mirror.apply_extra_first_publication([again], self.out.name, now=200)
        self.assertEqual(1, fetch.call_count)
        self.assertEqual(1500000000000, again["first_published_ms"])

    def test_negative_proof_cached_and_not_refetched(self):
        entry = self.entry(source_url="https://github.com/owner/demo")
        with mock.patch.object(mirror, "_repo_first_release",
                               return_value=None) as fetch, \
                mock.patch.object(mirror, "_github_first_time_budget",
                                  return_value=10):
            mirror.apply_extra_first_publication([entry], self.out.name, now=100)
            mirror.apply_extra_first_publication([entry], self.out.name, now=200)
        self.assertEqual(1, fetch.call_count)
        self.assertNotIn("first_published_ms", entry)

    def test_dated_entry_untouched(self):
        entry = self.entry(source="official", first_published_ms=1,
                           first_published_url="https://example.com/x")
        mirror.apply_extra_first_publication([entry], self.out.name, now=100)
        self.assertEqual(1, entry["first_published_ms"])


if __name__ == "__main__":
    unittest.main()
