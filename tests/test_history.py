"""Version histories for the helper's Previous versions dialog."""
import json
import os
import tempfile
import unittest
from unittest import mock

import mirror


def release(tag, asset, body, prerelease=False, published="2026-01-02T00:00:00Z"):
    return {"tag_name": tag, "prerelease": prerelease, "body": body,
            "published_at": published, "assets": [{"name": asset}]}


class MergeTests(unittest.TestCase):
    def test_earlier_source_wins_and_later_fills_gaps(self):
        merged = mirror.merge_history(
            [mirror.history_record("1.2", "stable", 0, "English notes.")],
            [{"version": "v1.2", "channel": "stable", "date": 5, "changelog": "Other."},
             {"version": "1.1", "channel": "stable", "date": 3, "changelog": "Old."}],
        )
        self.assertEqual(
            [(r["version"], r["date"], r["changelog"]) for r in merged],
            [("1.2", 5, "English notes."), ("1.1", 3, "Old.")],
        )

    def test_download_counts_come_from_the_first_source_that_knows_one(self):
        merged = mirror.merge_history(
            [mirror.history_record("1.2", "stable", 0, "", "", None),
             mirror.history_record("1.1", "stable", 0, "", "", 9)],
            [{"version": "1.2", "downloads": 5}, {"version": "1.1", "downloads": 3},
             {"version": "1.0", "downloads": -1}],
        )
        self.assertEqual([r.get("downloads") for r in merged], [5, 9, None])

    def test_channels_stay_separate_and_junk_is_dropped(self):
        merged = mirror.merge_history([
            {"version": "2.0", "channel": "beta"}, {"version": "2.0"}, {"version": ""}, "x",
        ])
        self.assertEqual(sorted(r["channel"] for r in merged), ["beta", "stable"])

    def test_the_limit_keeps_the_newest(self):
        merged = mirror.merge_history(
            [{"version": f"1.{n}"} for n in range(mirror.HISTORY_LIMIT + 5)])
        self.assertEqual(len(merged), mirror.HISTORY_LIMIT)
        self.assertEqual(merged[0]["version"], f"1.{mirror.HISTORY_LIMIT + 4}")


class ReleaseListingTests(unittest.TestCase):
    def test_every_release_of_a_family_lands_on_its_candidate(self):
        candidates = mirror._release_asset_candidates_from_records("o/r", [
            release("v2.0", "tool-2.0.nvda-addon", "Two."),
            release("v1.0", "tool-1.0.nvda-addon", "One."),
            release("v1.5b", "tool-1.5.nvda-addon", "Beta.", prerelease=True),
            dict(release("v0.9", "tool-0.9.nvda-addon", "Old."),
                 assets=[{"name": "tool-0.9.nvda-addon", "download_count": 12,
                          "browser_download_url": "https://github.com/o/r/releases/download/v0.9/tool-0.9.nvda-addon"}]),
            {"tag_name": "draft", "draft": True, "assets": [{"name": "tool-3.0.nvda-addon"}]},
        ])
        stable = next(c for c in candidates if c["channel"] == "stable")
        self.assertEqual(
            [(r["version"], r["channel"], r["changelog"]) for r in stable["history"]],
            [("2.0", "stable", "Two."), ("1.5", "beta", "Beta."), ("1.0", "stable", "One."),
             ("0.9", "stable", "Old.")],
        )
        self.assertEqual(stable["history"][-1]["downloads"], 12)
        self.assertNotIn("downloads", stable["history"][0])
        self.assertEqual(stable["history"][-1]["url"],
                         "https://github.com/o/r/releases/download/v0.9/tool-0.9.nvda-addon")

    def test_a_cached_candidate_without_history_is_relisted_once(self):
        candidate = {"release_tag": "v1", "first_published_at": None, "highest_asset": True}
        self.assertTrue(mirror._needs_release_history({"candidates": [candidate]}))
        candidate["history"] = []
        self.assertFalse(mirror._needs_release_history({"candidates": [candidate]}))
        # Cached before download links were recorded: relisted once more.
        candidate["history"] = [{"version": "1.0", "changelog": ""}]
        self.assertTrue(mirror._needs_release_history({"candidates": [candidate]}))


class WriteTests(unittest.TestCase):
    def test_files_accumulate_and_drop_unpublished_add_ons(self):
        with tempfile.TemporaryDirectory() as out:
            row = {"addonId": "Tool", "addonVersionName": "1.0", "channel": "stable",
                   "submissionTime": 1, "changelog": "One."}
            gone = dict(row, addonId="Gone")
            mirror.write_histories(out, [row, gone], {}, official=False)
            row = dict(row, addonVersionName="2.0", changelog="Two.")
            with mock.patch.object(mirror, "log"):
                mirror.write_histories(out, [row], {}, official=False)
            with open(os.path.join(out, "history", "tool.json"), encoding="utf-8") as f:
                versions = [r["version"] for r in json.load(f)]
            self.assertEqual(versions, ["2.0", "1.0"])
            self.assertFalse(os.path.exists(os.path.join(out, "history", "gone.json")))


if __name__ == "__main__":
    unittest.main()
