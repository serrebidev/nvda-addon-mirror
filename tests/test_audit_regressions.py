"""Regressions found by the 2026-12-22 audit of mirror.py."""
import http.client
import io
import json
import os
import tarfile
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError, URLError

import mirror


def http_error(code):
    error = HTTPError("https://api.invalid", code, "refused", None, None)
    error.close()
    return error


def release_state(*names, repo="found/addon"):
    candidates = [{"repo": repo, "asset_name": name, "release_tag": "v1.0",
                   "download_url": f"https://github.com/{repo}/releases/download/v1.0/{name}",
                   "cache_key": f"{repo}/{name}"} for name in names]
    return candidates, {"etag": '"e"', "candidates": candidates, "latest_version": [1, 0, 0]}


class GitHubDiscoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = os.path.join(directory.name, "owners.json")
        self.cache = os.path.join(directory.name, "cache.json")
        with open(self.config, "w", encoding="utf-8") as f:
            json.dump({"logins": ["example"]}, f)
        self.checked = []
        self.states = {}
        self.stamps = {}
        self.owned = set()
        self.discovery_error = None

    def discovery(self):
        with open(self.cache, encoding="utf-8") as f:
            return json.load(f)["__discovery__"]

    def expire(self, *keys):
        with open(self.cache, encoding="utf-8") as f:
            cache = json.load(f)
        for key in keys:
            cache["__discovery__"][key] = 0
        with open(self.cache, "w", encoding="utf-8") as f:
            json.dump(cache, f)

    def build(self):
        self.checked = []

        def state(repo, previous_state=None):
            self.checked.append(repo)
            return self.states.get(repo) or ([], {"etag": None, "candidates": [],
                                                  "latest_version": None})

        def entry(item):
            return {"name": item["asset_name"], "version": "1.0", "channel": "stable",
                    "download_url": item["download_url"], "source": "github_owner"}

        names = mock.Mock(side_effect=self.discovery_error,
                          return_value=(set(self.owned), {}))
        with mock.patch.object(mirror, "GITHUB_TOKEN", "token"), \
                mock.patch.object(mirror, "_github_owner_repository_names", names), \
                mock.patch.object(mirror, "_github_search_repository_stamps",
                                  side_effect=lambda: dict(self.stamps)), \
                mock.patch.object(mirror, "_github_first_time_budget", return_value=50), \
                mock.patch.object(mirror, "_github_release_asset_state", side_effect=state), \
                mock.patch.object(mirror, "_github_asset_entry", side_effect=entry):
            return [e["name"] for e in mirror.fetch_github_owners(self.config, self.cache)]

    def test_an_add_on_found_by_search_stays_published(self):
        self.owned = {"example/own"}
        self.stamps = {"found/addon": "t1", "found/nothing": "t1"}
        self.states["found/addon"] = release_state("x-1.0.nvda-addon")
        self.assertEqual(["x-1.0.nvda-addon"], self.build())
        # The next build, then one after the daily owner scan and search.
        self.assertEqual(["x-1.0.nvda-addon"], self.build())
        self.assertEqual(["found/addon"], self.checked)
        self.expire("last_owner_scan", "last_search_scan")
        self.assertEqual(["x-1.0.nvda-addon"], self.build())
        self.assertNotIn("found/nothing", self.checked)
        self.assertEqual(["found/addon"], self.discovery()["search_repositories"])

    def test_a_queued_search_repository_survives_the_owner_scan(self):
        self.owned = {"example/own"}
        self.stamps = {"found/addon": "t1"}
        self.states["found/addon"] = release_state("x-1.0.nvda-addon")
        self.build()
        with open(self.cache, encoding="utf-8") as f:
            data = json.load(f)
        found = data["__discovery__"]
        found.update(pending_repositories=["found/addon"], addon_repositories=[],
                     release_state={}, last_owner_scan=0)
        with open(self.cache, "w", encoding="utf-8") as f:
            json.dump({"__discovery__": found}, f)
        self.assertEqual(["x-1.0.nvda-addon"], self.build())

    def test_repositories_lost_before_search_results_were_kept_are_searched_again(self):
        self.stamps = {"found/addon": "t1"}
        self.states["found/addon"] = release_state("x-1.0.nvda-addon")
        with open(self.cache, "w", encoding="utf-8") as f:
            json.dump({"__discovery__": {
                "scanned_repositories": ["example/own"], "search_seen": {"found/addon": "t1"},
                "last_search_scan": 9999999999}}, f)
        self.assertEqual(["x-1.0.nvda-addon"], self.build())

    def test_search_publishes_only_released_assets(self):
        self.stamps = {"found/addon": "t1"}
        candidates, state = release_state("x-1.0.nvda-addon")
        self.states["found/addon"] = (candidates, dict(state, committed_candidates=candidates))
        self.assertEqual([], self.build())
        self.assertEqual([], self.build())

    def test_search_never_queues_an_excluded_repository(self):
        with open(self.config, "w", encoding="utf-8") as f:
            json.dump({"owners": [{"login": "example", "exclude_repositories": ["Skip"]}]}, f)
        self.stamps = {"example/skip": "t1"}
        self.build()
        self.assertEqual([], self.checked)

    def test_a_repository_over_the_search_budget_is_queued_next_time(self):
        with mock.patch.object(mirror, "GITHUB_SEARCH_DISCOVERY_BUDGET", 1):
            queued, seen = mirror._search_discovery_updates(
                {"a/one": "t2", "b/two": "t2"}, set(), {"b/two": "t1"})
            self.assertEqual({"a/one"}, queued)
            again, _seen = mirror._search_discovery_updates(
                {"a/one": "t2", "b/two": "t2"}, set(), seen)
        self.assertEqual({"b/two"}, again)

    def test_a_network_fault_in_owner_discovery_keeps_cached_repositories(self):
        self.owned = {"example/own"}
        self.states["example/own"] = release_state("x-1.0.nvda-addon", repo="example/own")
        self.build()
        for error in (URLError("offline"), http.client.IncompleteRead(b"")):
            self.expire("last_owner_scan")
            self.discovery_error = error
            with self.subTest(error=type(error).__name__):
                self.assertEqual(["x-1.0.nvda-addon"], self.build())


class ForkParentTests(unittest.TestCase):
    def test_an_unreachable_parent_costs_only_its_fork(self):
        fork = {"repo": "example/fork", "asset_name": "x-2.0.nvda-addon", "release_tag": "v2.0"}
        own = {"repo": "example/own", "asset_name": "y-1.0.nvda-addon", "release_tag": "v1.0"}
        for error in (http_error(404), http_error(403), URLError("offline")):
            with self.subTest(error=str(error)), mock.patch.object(
                    mirror, "_github_release_asset_state", side_effect=error):
                kept, states, rejected = mirror._filter_fork_candidates(
                    [fork, own], {"example/fork": "upstream/original"}, {}, {})
                self.assertEqual([own], kept)
                self.assertEqual({}, states)
                self.assertIn("could not be checked", rejected[0]["reason"])


class CommittedTreeTests(unittest.TestCase):
    def test_an_unchanged_release_list_still_rechecks_a_nonempty_tree(self):
        old, new = [{"asset_name": "x-1.0.nvda-addon"}], [{"asset_name": "x-2.0.nvda-addon"}]
        previous = {"etag": '"e"', "candidates": old, "committed_candidates": old,
                    "latest_version": None, "default_branch": "main", "tree_etag": '"t"'}
        with mock.patch.object(mirror, "_needs_release_history", return_value=False), \
                mock.patch.object(mirror, "_github_json_conditional",
                                  return_value=(None, '"e"', True)), \
                mock.patch.object(mirror, "_github_committed_candidates",
                                  return_value=(new, {"etag": '"t2"', "branch": "main"})):
            candidates, state = mirror._github_release_asset_state("example/tree", previous)
        self.assertEqual(new, candidates)
        self.assertEqual('"t2"', state["tree_etag"])


class NetworkFaultTests(unittest.TestCase):
    def test_a_virustotal_fault_is_an_answer_not_a_crash(self):
        for error in (URLError("offline"), TimeoutError(), http.client.IncompleteRead(b"")):
            with self.subTest(error=type(error).__name__), \
                    mock.patch.object(mirror, "urlopen", side_effect=error):
                self.assertEqual((0, None), mirror._vt_request("files/x", "k"))

    def test_a_refused_submission_for_quota_ends_the_day(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "vt.json")
            entry = {"name": "x", "source": "ru", "sha256": "a" * 64,
                     "download_url": "https://host.invalid/x.nvda-addon"}
            answers = [(404, None), (429, None)]
            with mock.patch.object(mirror.time, "sleep"), \
                    mock.patch.object(mirror, "_vt_request", side_effect=answers) as asked:
                mirror.virustotal_scans([entry, dict(entry, sha256="b" * 64)],
                                        now=1000.0, cache_path=path, key="k")
            self.assertEqual(2, asked.call_count)

    def test_the_official_store_fails_over_on_a_broken_answer(self):
        for error in (http.client.IncompleteRead(b""), json.JSONDecodeError("x", "", 0)):
            with self.subTest(error=type(error).__name__), \
                    mock.patch.object(mirror, "http_get_json", side_effect=[error, []]):
                self.assertEqual([], mirror.fetch_official())

    def test_nvda_version_lookups_survive_a_truncated_answer(self):
        error = http.client.IncompleteRead(b"")
        with mock.patch.object(mirror, "http_get", side_effect=error):
            self.assertIsNone(mirror.current_nvda_api_version())
            self.assertEqual(mirror.FALLBACK_BACK_COMPAT_TO, mirror.back_compat_to_version())
            self.assertTrue(mirror.load_nvda_api_version_entries(refresh=True))

    def test_http_get_encodes_a_space(self):
        with mock.patch.object(mirror, "urlopen") as opened:
            mirror.http_get("https://host.invalid/a b%20c.zip")
        self.assertEqual("https://host.invalid/a%20b%20c.zip",
                         opened.call_args.args[0].full_url)


class OfficialHistoryTests(unittest.TestCase):
    def test_an_unusable_archive_is_not_refetched_every_build(self):
        big = b"x" * 10
        for body, limit in ((b"not a tar", 1000), (big, 5)):
            state = {}
            with self.subTest(body=body), \
                    mock.patch.object(mirror, "OFFICIAL_HISTORY_MAX_BYTES", limit), \
                    mock.patch.object(mirror, "http_get_conditional",
                                      return_value=(body, '"e"', None)) as fetched:
                mirror.official_history(state, now=1e9)
                mirror.official_history(state, now=1e9 + 1800)
                self.assertEqual(1, fetched.call_count)
                self.assertNotIn("official_etag", state)

    def test_a_truncated_gzip_is_unreadable_not_fatal(self):
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w:gz") as archive:
            info = tarfile.TarInfo("r/addons/x/1.json")
            info.size = 5000
            archive.addfile(info, io.BytesIO(os.urandom(5000)))
        damaged = bytearray(raw.getvalue())
        damaged[40:60] = b"\xff" * 20
        with mock.patch.object(mirror, "http_get_conditional",
                               return_value=(bytes(damaged), None, None)):
            self.assertEqual({}, mirror.official_history({}, now=1e9))


class ManifestTextTests(unittest.TestCase):
    def test_quoting_the_way_configobj_reads_it(self):
        text = (
            "name = demo\n"
            "summary = 'Single quoted'  # why\n"
            "description = '''First\n"
            "version = 9.9\n"
            "last''' # done\n"
            "author = \"Me\" # comment\n"
            "changelog = \"\"\"one\n"
            "url = https://wrong.invalid\n"
            "\"\"\"\n"
            "url = https://right.invalid/#top\n"
            "version = 1.2\n"
        )
        value = lambda key: mirror._manifest_value(text, key)  # noqa: E731
        self.assertEqual("Single quoted", value("summary"))
        self.assertEqual("First\nversion = 9.9\nlast", value("description"))
        self.assertEqual("Me", value("author"))
        self.assertEqual("https://right.invalid/#top", value("url"))
        self.assertEqual("1.2", value("version"))
        self.assertEqual("1.2", mirror._manifest_scalar(text, "version"))

    def test_an_unclosed_block_does_not_hide_later_keys(self):
        text = 'description = """never closed\nversion = 1.2\n'
        self.assertEqual("1.2", mirror._manifest_value(text, "version"))

    def test_an_indented_name_is_renamed(self):
        renamed = mirror._rename_manifest_name("  name = old\nversion = 1\n", "new")
        self.assertEqual("new", mirror._manifest_name(renamed))


class PinnedHeadTests(unittest.TestCase):
    URL = "https://host.invalid/x.nvda-addon"

    def test_an_outage_keeps_the_last_known_identity(self):
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(mirror, "PINNED_BUNDLE_CACHE_PATH", directory), \
                mock.patch.object(mirror, "PINNED_STATE_PATH",
                                  os.path.join(directory, "pinnedState.json")):
            response = mock.MagicMock()
            response.__enter__.return_value = response
            response.headers = {"ETag": '"abc"', "Content-Length": "9"}
            with mock.patch.object(mirror, "urlopen", return_value=response):
                known = mirror._pinned_url_asset(self.URL)
            for error in (URLError("offline"), http.client.RemoteDisconnected()):
                with mock.patch.object(mirror, "urlopen", side_effect=error):
                    self.assertEqual(known, mirror._pinned_url_asset(self.URL))


class EmptyRepositoryTests(unittest.TestCase):
    def test_an_empty_repository_has_no_files_rather_than_failing(self):
        # GitHub's tree API: 409 "Git Repository is empty."
        for code in (404, 409):
            with self.subTest(code=code), \
                    mock.patch.object(mirror, "_github_json",
                                      return_value={"default_branch": "main"}), \
                    mock.patch.object(mirror, "_github_json_conditional",
                                      side_effect=http_error(code)):
                self.assertEqual(([], {"etag": None, "branch": None}),
                                 mirror._github_committed_candidates("o/empty"))


class FailingDownloadTests(unittest.TestCase):
    def drop(self, entries, cache):
        kept, rejected = mirror.drop_failing_downloads(entries, cache)
        return [e["download_url"] for e in kept], [r["addonId"] for r in rejected]

    def entry(self, url, name="add-on", version="2", **extra):
        return dict({"name": name, "version": version, "download_url": url,
                     "source": "es", "channel": "stable"}, **extra)

    def test_a_dead_stable_row_yields_to_a_live_dev_one(self):
        dead = self.entry("https://h.invalid/dead")
        live = self.entry("https://h.invalid/live", "Add_on", "3-dev", channel="dev")
        cache = {dead["download_url"]: {"error": "HTTP Error 404", "version": "2"}}
        self.assertEqual(([live["download_url"]], ["add-on"]), self.drop([dead, live], cache))

    def test_the_only_copy_or_a_new_version_is_still_tried(self):
        dead = self.entry("https://h.invalid/dead")
        cache = {dead["download_url"]: {"error": "HTTP Error 404", "version": "2"}}
        self.assertEqual(([dead["download_url"]], []), self.drop([dead], cache))
        update = dict(dead, version="4")
        live = self.entry("https://h.invalid/live")
        self.assertEqual(2, len(self.drop([update, live], cache)[0]))

    def test_an_unencodable_host_fails_only_its_own_row(self):
        _record, error = mirror.cached_download(
            {"download_url": "https://a..invalid/x.nvda-addon", "version": "1"})
        self.assertTrue(error)


class SmallInputTests(unittest.TestCase):
    def test_a_percent_encoded_folder_is_decoded_once(self):
        self.assertEqual(("o/r", "my add-ons"), mirror._raw_file_folder(
            "https://raw.githubusercontent.com/o/r/main/my%20add-ons/a.nvda-addon"))

    def test_an_odd_digit_is_not_a_download_count(self):
        self.assertIsNone(mirror.catalog_download_count(
            {"link": "https://host.invalid/x", "downloads": "\u00b2"}))

    def test_rejected_page_ids_are_unique(self):
        page = mirror.build_rejected_page(
            [{"addonId": "a", "source": "ru", "reason": reason}
             for reason in ("release 1.0", "release 1-0")], {"accepted": 0})
        self.assertEqual(1, page.count("<section id='release-1-0'>"))
        self.assertEqual(1, page.count("<section id='release-1-0-2'>"))

    def test_rejected_page_has_one_heading_per_kind_of_reason(self):
        reasons = [f"duplicate: ru entry ({version}) won for the same add-on and channel"
                   for version in ("1.0", "2.0")] + ["VirusTotal: 7 engines flag it as malicious"]
        page = mirror.build_rejected_page(
            [{"addonId": "a", "source": "ru", "reason": reason} for reason in reasons],
            {"accepted": 0})
        self.assertEqual(2, page.count("<section"))
        for reason in reasons:
            self.assertIn(f"<td>{reason}</td>", page)

    def test_a_missing_description_comes_from_another_row(self):
        rows = [{"name": "DotPad", "source": "github_owner", "description": " "},
                {"name": "dotPad", "source": "official", "description": "Braille."},
                {"name": "dotPad", "source": "es", "description": "Worse."},
                {"name": "other", "source": "es"}]
        mirror.borrow_descriptions(rows)
        self.assertEqual(["Braille.", "Braille.", "Worse.", ""],
                         [row["description"] for row in rows])

    def test_html_formatting_is_removed_and_other_brackets_stay(self):
        self.assertEqual("RoutesFav is bold", mirror.strip_html_formatting(
            "<em>RoutesFav</em>is <b><i>bold</i></b>"))
        for text in ("Moves to <main>", "a < b and b > c", "press <p> twice"):
            self.assertEqual(text, mirror.strip_html_formatting(text))

    def test_a_first_release_after_this_version_is_not_published(self):
        day = 24 * 60 * 60 * 1000
        for gap, kept in ((-5 * day, True), (day // 2, True), (30 * day, False)):
            row = mirror.transform({
                "name": "a", "version": "1.0", "source": "github_owner",
                "download_url": "https://h.invalid/a (2).nvda-addon",
                "submission_ms": 1600000000000, "first_published_ms": 1600000000000 + gap,
                "first_published_url": "https://h.invalid/r"}, "0" * 64)
            self.assertEqual(kept, "originalPublicationTime" in row)
            self.assertEqual("https://h.invalid/a%20(2).nvda-addon", row["URL"])

    def test_an_unreadable_cache_is_an_empty_one(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "cache.json")
            for body in (b"\xff\xfe\x00", b"[1]"):
                with open(path, "wb") as f:
                    f.write(body)
                self.assertEqual({}, mirror.load_json_cache(path))
                self.assertEqual({}, mirror.load_hashcache(path))
                self.assertEqual({}, mirror._load_github_owner_cache(path))


if __name__ == "__main__":
    unittest.main()
