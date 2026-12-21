import io
import os
import sys
import tempfile
import types
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import mirror  # noqa: E402

CLAM_VERSION = "ClamAV 1.5.5/28198/Mon Nov 30 23:26:42 2026"
NOW = mirror.time.mktime(mirror.time.strptime(
    "Mon Nov 30 23:26:42 2026", "%a %b %d %H:%M:%S %Y")) + 3600
SHA = "a" * 64
CLEAN = {"result": "clean", "signatures": [], "database": "28198", "checked": 900.0}


def entry(source="bestmidi", sha=SHA):
    return {"name": "demo", "channel": "stable", "source": source,
            "version": "1.0", "download_url": "https://host.invalid/x.nvda-addon",
            "sha256": sha}


def bundle_bytes():
    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("manifest.ini",
                         "name = demo\nversion = 1.0\n"
                         "minimumNVDAVersion = 2023.1\nlastTestedNVDAVersion = 2026.1\n")
    return bundle.getvalue()


class FakeClamscan(unittest.TestCase):
    """subprocess.run faked the way the voice pack tests fake it."""

    def setUp(self):
        self.calls = []
        self.stdout, self.code = "", 0
        patcher = mock.patch("subprocess.run", side_effect=self.fake_run)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_run(self, args, **_kwargs):
        self.calls.append(args)
        if args[1] == "--version":
            return types.SimpleNamespace(stdout=CLAM_VERSION + "\n", returncode=0)
        return types.SimpleNamespace(
            stdout=self.stdout.replace("PATH", args[-1]), returncode=self.code)

    def scans(self):
        return [args for args in self.calls if args[1] != "--version"]

    def scanner(self, cache):
        return mirror.clamav_addon_scanner(cache, NOW, clamscan="clamscan")


class AddonScannerTests(FakeClamscan):
    def test_no_opt_in_no_scanner(self):
        with mock.patch.dict(os.environ, {"MIRROR_CLAMSCAN": ""}):
            self.assertIsNone(mirror.clamav_addon_scanner({}, NOW))
        self.assertEqual([], self.calls)

    def test_stale_signatures_scan_nothing(self):
        stale = NOW + mirror.CLAMAV_MAX_DB_AGE_SECONDS
        self.assertIsNone(mirror.clamav_addon_scanner({}, stale, clamscan="clamscan"))

    def test_a_clean_verdict_is_cached_by_hash_and_never_rescanned(self):
        cache = {}
        scanner = self.scanner(cache)
        mirror.clamav_scan_captured(scanner, SHA, b"bytes", NOW)
        self.assertEqual({"checked": NOW, "result": "clean", "signatures": [],
                          "database": "28198"}, cache[SHA])
        self.assertTrue(scanner["changed"])
        self.assertEqual(1, len(self.scans()))
        mirror.clamav_scan_captured(scanner, SHA, b"bytes", NOW)
        self.assertEqual(1, len(self.scans()))

    def test_infected_and_incomplete_are_cached_as_themselves(self):
        self.code = 1
        for stdout, result, signatures in (
                ("PATH: Win.Trojan.Agent-1 FOUND\n", "infected", ["Win.Trojan.Agent-1"]),
                ("PATH: Heuristics.Limits.Exceeded.MaxFileSize FOUND\n", "incomplete",
                 ["Heuristics.Limits.Exceeded.MaxFileSize"])):
            with self.subTest(result=result):
                self.stdout, cache = stdout, {}
                mirror.clamav_scan_captured(self.scanner(cache), SHA, b"bytes", NOW)
                self.assertEqual(result, cache[SHA]["result"])
                self.assertEqual(signatures, cache[SHA]["signatures"])

    def test_a_failed_scan_records_nothing_and_stops_the_build(self):
        self.code = 2
        cache = {}
        scanner = self.scanner(cache)
        mirror.clamav_scan_captured(scanner, SHA, b"bytes", NOW)
        self.assertEqual({}, cache)
        self.assertTrue(scanner["failed"])
        mirror.clamav_scan_captured(scanner, "b" * 64, b"bytes", NOW)
        self.assertEqual(1, len(self.scans()))

    def test_uncaptured_and_oversize_bodies_earn_no_record(self):
        cache = {}
        scanner = self.scanner(cache)
        mirror.clamav_scan_captured(scanner, SHA, None, NOW)
        mirror.clamav_scan_captured(scanner, SHA, b"", NOW)
        with mock.patch.object(mirror, "CLAMAV_MAX_BYTES", 4):
            mirror.clamav_scan_captured(scanner, SHA, b"12345", NOW)
        self.assertEqual({}, cache)
        self.assertEqual([], self.scans())

    def test_the_run_deadline_stops_further_scans(self):
        cache = {}
        scanner = self.scanner(cache)
        scanner["deadline"] = 0
        mirror.clamav_scan_captured(scanner, SHA, b"bytes", NOW)
        self.assertEqual({}, cache)
        self.assertEqual([], self.scans())


class CapturedDownloadTests(FakeClamscan):
    def download(self, clamav):
        body = bundle_bytes()
        e = {"name": "demo", "version": "1.0", "catalog_version": "1.0",
             "download_url": "https://host.invalid/x.nvda-addon"}
        with mock.patch.object(mirror, "sha256_stream",
                               return_value=(SHA, len(body), '"1"', None, body)):
            return mirror.cached_download(
                e, {}, now=1000, capture_limit=mirror.MANIFEST_CAPTURE_LIMIT,
                clamav=clamav)

    def test_bytes_the_build_fetched_anyway_are_scanned_once(self):
        cache = {}
        record, error = self.download(self.scanner(cache))
        self.assertEqual((SHA, None), (record["sha256"], error))
        self.assertEqual("clean", cache[SHA]["result"])
        self.assertEqual(1, len(self.scans()))

    def test_no_scanner_no_scan(self):
        record, error = self.download(None)
        self.assertEqual((SHA, None), (record["sha256"], error))
        self.assertEqual([], self.calls)


class GateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        patcher = mock.patch.object(
            mirror, "VT_CACHE_PATH", os.path.join(directory.name, "vt.json"))
        patcher.start()
        self.addCleanup(patcher.stop)
        sleep = mock.patch.object(mirror.time, "sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def gate(self, entries, clamav_cache=None):
        with mock.patch.dict(os.environ, {"VT_API_KEY": "k"}), \
                mock.patch.object(mirror, "_vt_request", return_value=(404, None)):
            return mirror.virustotal_gate(
                [(e, e["sha256"], 1) for e in entries], [], clamav_cache=clamav_cache)

    def test_a_clean_verdict_marks_the_row_without_inventing_vt_data(self):
        e = entry()
        kept, held = self.gate([e], {SHA: dict(CLEAN)})
        self.assertEqual((1, []), (len(kept), held))
        self.assertEqual("clean", e["clamav"]["result"])
        row = mirror.transform(e, SHA)
        self.assertEqual("clean", row["clamav"]["result"])
        self.assertNotIn("scanResults", row)
        self.assertNotIn("vtScanUrl", row)

    def test_an_infected_verdict_removes_the_row(self):
        bad = {"result": "infected", "signatures": ["Win.Trojan.X"],
               "database": "28198", "checked": 900.0}
        kept, held = self.gate([entry()], {SHA: bad})
        self.assertEqual([], kept)
        self.assertEqual("ClamAV: Win.Trojan.X", held[0]["reason"])

    def test_an_incomplete_verdict_is_attached_but_is_not_clean(self):
        partial = {"result": "incomplete",
                   "signatures": ["Heuristics.Limits.Exceeded.MaxFileSize"],
                   "database": "28198", "checked": 900.0}
        e = entry()
        kept, held = self.gate([e], {SHA: partial})
        self.assertEqual((1, []), (len(kept), held))
        self.assertEqual("incomplete", e["clamav"]["result"])

    def test_a_clamav_clean_file_is_still_asked_about_on_virustotal(self):
        # Owner, 2026-12-20: VirusTotal runs too. A ClamAV clearance never
        # takes a file out of the VirusTotal queue; either scanner flagging
        # it is what removes it.
        stats = {"malicious": 0, "suspicious": 0, "undetected": 60, "harmless": 0}
        calls = []

        def fake(path, key, data=None):
            calls.append(path)
            return 200, {"data": {"attributes": {"last_analysis_stats": stats}}}

        e = entry()
        with mock.patch.dict(os.environ, {"VT_API_KEY": "k"}), \
                mock.patch.object(mirror, "_vt_request", side_effect=fake):
            kept, held = mirror.virustotal_gate(
                [(e, e["sha256"], 1)], [], clamav_cache={SHA: dict(CLEAN)})
        self.assertEqual(["files/" + SHA], calls)
        self.assertEqual((1, []), (len(kept), held))
        self.assertEqual("clean", e["clamav"]["result"])
        self.assertIn("scan_results", e)

    def test_no_verdict_cache_means_no_clamav_field(self):
        e = entry()
        kept, _held = self.gate([e], {})
        self.assertEqual(1, len(kept))
        self.assertNotIn("clamav", mirror.transform(e, SHA))

    def test_an_official_row_without_local_bytes_carries_no_mark(self):
        # Official-store rows are never downloaded, so no verdict can exist
        # for them in the cache: the field stays absent, never invented.
        e = entry(source="official")
        kept, _held = self.gate([e], {})
        self.assertEqual(1, len(kept))
        self.assertNotIn("clamav", mirror.transform(e, SHA))


if __name__ == "__main__":
    unittest.main()
