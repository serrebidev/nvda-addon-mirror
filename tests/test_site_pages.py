"""The home page offers the helper the store lists, in plain current words."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import mirror  # noqa: E402


class EscapeTests(unittest.TestCase):
    def test_every_html_special_character_is_escaped(self):
        self.assertEqual("&lt;a href=&#x27;x&#x27; title=&quot;&amp;&quot;&gt;",
                         mirror._esc("<a href='x' title=\"&\">"))
        self.assertEqual("3", mirror._esc(3))


class HomePageTests(unittest.TestCase):
    def test_it_offers_the_catalogs_helper_and_a_readable_build_time(self):
        stats = {"accepted": 2124, "generated_at": "2026-12-01T22:06:39.246445+00:00",
                 "helper": {"version": "1.19.2", "url": "https://example.invalid/h-1.19.2.nvda-addon"}}
        with mock.patch.object(mirror, "latest_helper_version") as lookup:
            page = mirror._build_index_html(stats, [{}] * 3, "https://nvda.serrebiradio.com")
        lookup.assert_not_called()
        first_link = page.partition('href="')[2].partition('"')[0]
        self.assertEqual(stats["helper"]["url"], first_link)
        self.assertIn("Serrebi Add-on Store 1.19.2", page)
        self.assertIn("1 December 2026 at 22:06 UTC", page)
        self.assertIn("3 candidates were left out", page)
        self.assertIn("No original add-on downloads come from this server.", page)
        self.assertIn("a small number of repackaged add-ons", page)
        self.assertNotIn("kept out of the store list", page)

    def test_without_a_catalog_row_it_asks_forgejo(self):
        with mock.patch.object(mirror, "latest_helper_version", return_value="1.0.0"):
            page = mirror._build_index_html({"generated_at": "bad"}, [], "https://x.invalid")
        self.assertIn(mirror.helper_download_url("1.0.0"), page)


if __name__ == "__main__":
    unittest.main()
