"""nvda.ru voice packs: voices.json rows, their VirusTotal scans and the helper tab."""
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

import mirror

VOICES_PATH = Path(__file__).resolve().parents[1] / "helper" / "globalPlugins" / "_addonStoreVoices.py"
URL = "https://nvda.ru/file/Neural/te-IN/NeuralVoices-voice-Shruti-Natural-Telugu-India.nvda-addon"
SHA = "a" * 64


def neural():
    return {
        "name": "NeuralVoices-voice-Shruti-Natural-Telugu-India", "version": "6.0.69700",
        "summary": "NeuralVoices (Шрути, Телугу, Индия)",
        "description": "Голоса Microsoft NeuralVoices.\nШрути, Женский взрослый голос.",
        "download_url": URL, "min_nvda": (2020, 1, 0), "last_tested": (2099, 1, 0),
        "submission_ms": 1791566762000, "asset_download_count": 0,
        "category": "synth-voice", "subcategory": "neural", "source": "ru",
    }


class VoiceRecordTests(unittest.TestCase):
    def test_a_voice_becomes_an_english_catalog_row_without_a_hash(self):
        row = mirror.voice_record(neural())
        self.assertEqual("Shruti Natural Telugu India", row["displayName"])
        self.assertEqual("Female voice for Microsoft NeuralVoices. Needs the NeuralVoices "
                         "add-on installed first.", row["description"])
        self.assertEqual("", row["sha256"])
        self.assertEqual({"major": 6, "minor": 0, "patch": 69700}, row["addonVersionNumber"])
        self.assertEqual({"major": 2099, "minor": 1, "patch": 0}, row["lastTestedVersion"])
        self.assertNotIn("assetDownloadCount", row)

    def test_vocalizer_one_names_its_language_in_english(self):
        entry = dict(neural(), name="vocalizer-expressive-voice-yelda Premium High",
                     summary="Vocalizer expressive1 (Турецкий голос Йельда Премиум высокий)",
                     subcategory="ve11")
        self.assertEqual("Turkish, Yelda Premium High", mirror.voice_record(entry)["displayName"])

    def test_only_voices_that_pass_virustotal_are_listed(self):
        clean, bad, unscanned = (mirror.voice_record(dict(neural(), name=name))
                                 for name in (neural()["name"], "other", "later"))
        clean["scanResults"] = {"virusTotal": [{"last_analysis_stats": {"malicious": 1}}], "vtScanUrl": "x"}
        bad["scanResults"] = {"virusTotal": [{"last_analysis_stats": {"malicious": 5}}], "vtScanUrl": "x"}
        with tempfile.TemporaryDirectory() as out:
            rejected = mirror.write_voice_packs(out, [clean, bad, unscanned])
            with open(os.path.join(out, mirror.VOICES_FILE), encoding="utf-8") as f:
                listed = json.load(f)
            with open(os.path.join(out, mirror.VOICES_PAGE), encoding="utf-8") as f:
                page = f.read()
        self.assertEqual([clean["addonId"]], [row["addonId"] for row in listed])
        self.assertEqual(["other"], [row["addonId"] for row in rejected])
        self.assertIn("Shruti Natural Telugu India", page)


class VoiceScanTests(unittest.TestCase):
    def setUp(self):
        self.voice = mirror.voice_record(neural())
        self.calls = []
        patcher = mock.patch.object(mirror.time, "sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def answer(self, responses):
        def request(path, key, data=None):
            self.calls.append(path)
            return responses[path]
        return mock.patch.object(mirror, "_vt_request", side_effect=request)

    def scan(self, cache_path, now, entries=()):
        return mirror.virustotal_scans(list(entries), now=now, cache_path=cache_path, key="k",
                                       voices=[self.voice])

    def test_a_voice_is_read_by_url_then_by_the_hash_virustotal_fetched(self):
        url_id = mirror._vt_url_id(URL)
        with tempfile.TemporaryDirectory() as folder:
            cache = os.path.join(folder, "vt.json")
            with self.answer({f"urls/{url_id}": (404, None), "urls": (200, {})}):
                self.scan(cache, 1000)
            self.assertEqual([f"urls/{url_id}", "urls"], self.calls)
            self.calls.clear()
            attributes = {"data": {"attributes": {"last_http_response_content_sha256": SHA}}}
            stats = {"data": {"attributes": {"last_analysis_stats": {"malicious": 0, "harmless": 60}}}}
            with self.answer({f"urls/{url_id}": (200, attributes), f"files/{SHA}": (200, stats)}):
                self.scan(cache, 1000 + mirror.VT_PENDING_RECHECK_SECONDS)
                self.scan(cache, 2000 + mirror.VT_PENDING_RECHECK_SECONDS)
        self.assertEqual([f"urls/{url_id}", f"files/{SHA}"], self.calls)
        self.assertEqual(f"https://www.virustotal.com/gui/file/{SHA}", self.voice["vtScanUrl"])

    def test_a_voice_clamav_cleared_still_gets_virustotal_later(self):
        url_id = mirror._vt_url_id(URL)
        with tempfile.TemporaryDirectory() as folder:
            cache = os.path.join(folder, "vt.json")
            with open(cache, "w", encoding="utf-8") as f:
                json.dump({"clam:" + URL: {"checked": 1, "result": "clean", "signatures": [],
                                           "database": "28198"}}, f)
            with self.answer({f"urls/{url_id}": (404, None), "urls": (200, {})}):
                self.scan(cache, 1000)
        self.assertEqual([f"urls/{url_id}", "urls"], self.calls)
        self.assertEqual("clean", self.voice["clamav"]["result"])
        self.assertNotIn("scanResults", self.voice)

    def test_english_voices_are_asked_about_first(self):
        other = mirror.voice_record(dict(neural(), download_url="https://nvda.ru/a.nvda-addon"))
        english = mirror.voice_record(dict(neural(), name="NeuralVoices-voice-Aria-Natural-English-United-States",
                                           download_url="https://nvda.ru/b.nvda-addon"))
        self.assertEqual([False, True], [mirror.is_english_voice(row) for row in (other, english)])
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(mirror, "VT_CALLS_PER_BUILD", 1),                 self.answer({f"urls/{mirror._vt_url_id('https://nvda.ru/b.nvda-addon')}": (200, {})}):
            mirror.virustotal_scans([], now=10**9, cache_path=os.path.join(folder, "vt.json"), key="k",
                                    voices=[other, english])
        self.assertEqual([f"urls/{mirror._vt_url_id('https://nvda.ru/b.nvda-addon')}"], self.calls)

    def test_a_stuck_submission_is_asked_about_weekly(self):
        now = 10**9
        fresh = {"checked": now - 3600, "submitted": now - 3600}
        stuck = {"checked": now - 3600, "submitted": now - mirror.VT_STUCK_SECONDS}
        self.assertEqual(mirror.VT_PENDING_RECHECK_SECONDS, mirror._vt_pending_wait(fresh, now))
        self.assertEqual(mirror.VT_RESUBMIT_SECONDS, mirror._vt_pending_wait(stuck, now))

    def test_a_stuck_file_virustotal_fetched_differently_is_asked_monthly(self):
        now = 10**9
        url = "https://nvda.ru/uploads/addons/x.nvda-addon"
        queued = {"data": {"attributes": {"last_analysis_stats": {}}}}
        for fetched, monthly in (("c" * 64, True), ("b" * 64, False)):
            self.calls.clear()
            with self.subTest(fetched=fetched), tempfile.TemporaryDirectory() as folder:
                cache = os.path.join(folder, "vt.json")
                with open(cache, "w", encoding="utf-8") as f:
                    json.dump({"b" * 64: {"checked": 0, "submitted": now - mirror.VT_STUCK_SECONDS}}, f)
                record = {"data": {"attributes": {"last_http_response_content_sha256": fetched}}}
                with self.answer({f"files/{'b' * 64}": (200, queued),
                                  f"urls/{mirror._vt_url_id(url)}": (200, record)}):
                    mirror.virustotal_scans([{"name": "x", "sha256": "b" * 64, "download_url": url}],
                                            now=now, cache_path=cache, key="k")
                with open(cache, encoding="utf-8") as f:
                    saved = json.load(f)["b" * 64]
                self.assertEqual(monthly, mirror._vt_pending_wait(saved, now) == mirror.VT_UNREACHABLE_SECONDS)
                self.assertEqual(2, len(self.calls))

    def test_voices_wait_while_any_add_on_file_is_due(self):
        entry = {"name": "addon", "sha256": "b" * 64, "download_url": "https://h/a.nvda-addon"}
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(mirror, "VT_CALLS_PER_BUILD", 1), \
                self.answer({f"files/{'b' * 64}": (200, {"data": {"attributes": {}}})}):
            self.scan(os.path.join(folder, "vt.json"), 1000, [entry])
        self.assertEqual([f"files/{'b' * 64}"], self.calls)


CLAM_VERSION = "ClamAV 1.5.5/28198/Mon Nov 30 23:26:42 2026"
CLAM_NOW = mirror.time.mktime(mirror.time.strptime("Mon Nov 30 23:26:42 2026", "%a %b %d %H:%M:%S %Y")) + 3600


class ClamAVFallbackTests(unittest.TestCase):
    def setUp(self):
        self.voice = mirror.voice_record(neural())
        self.scanned = []
        self.downloads = 0
        self.stdout, self.code = "", 0
        for patcher in (mock.patch.object(mirror.time, "sleep"),
                        mock.patch.object(mirror, "urlopen", side_effect=self.download),
                        mock.patch("subprocess.run", side_effect=self.clamd)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def download(self, request, timeout):
        self.downloads += 1
        return io.BytesIO(b"voice bytes")

    def clamd(self, args, **_kwargs):
        if args[1] == "--version":
            return types.SimpleNamespace(stdout=CLAM_VERSION + "\n", returncode=0)
        self.scanned.append((args[-1], os.path.exists(args[-1])))
        return types.SimpleNamespace(stdout=self.stdout.replace("PATH", args[-1]), returncode=self.code)

    def test_a_voice_is_downloaded_scanned_marked_clean_and_deleted_once(self):
        cache = {}
        self.assertTrue(mirror.clamav_voice_scans([self.voice], cache, CLAM_NOW, clamdscan="clamdscan"))
        [(path, existed)] = self.scanned
        self.assertTrue(existed)
        self.assertFalse(os.path.exists(path))
        record = cache["clam:" + URL]
        self.assertEqual(("clean", "28198"), (record["result"], record["database"]))
        self.assertFalse(mirror.clamav_voice_scans([self.voice], cache, CLAM_NOW, clamdscan="clamdscan"))
        self.assertEqual(1, self.downloads)

    def test_a_threat_is_infected_and_a_limit_is_only_incomplete(self):
        self.code = 1
        for stdout, result in (("PATH: Win.Trojan.Agent-1 FOUND\n", "infected"),
                               ("PATH: Heuristics.Limits.Exceeded.MaxFileSize FOUND\n", "incomplete")):
            with self.subTest(result=result):
                self.stdout, cache = stdout, {}
                mirror.clamav_voice_scans([self.voice], cache, CLAM_NOW, clamdscan="clamdscan")
                self.assertEqual(result, cache["clam:" + URL]["result"])

    def test_stale_signatures_scan_nothing(self):
        self.assertFalse(mirror.clamav_voice_scans(
            [self.voice], {}, CLAM_NOW + mirror.CLAMAV_MAX_DB_AGE_SECONDS, clamdscan="clamdscan"))
        self.assertEqual(0, self.downloads)

    def test_clamav_runs_only_once_virustotal_is_spent(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(mirror, "clamav_voice_scans", return_value=False) as clam, \
                mock.patch.object(mirror, "_vt_request", return_value=(404, None)):
            cache = os.path.join(folder, "vt.json")
            mirror.virustotal_scans([], now=CLAM_NOW, cache_path=cache, key="k", voices=[self.voice])
            clam.assert_not_called()
            with open(cache, "w", encoding="utf-8") as f:
                json.dump({"__budget__": {"day": mirror.time.strftime("%Y-%m-%d", mirror.time.gmtime(CLAM_NOW)),
                                          "used": mirror.VT_DAILY_BUDGET}}, f)
            mirror.virustotal_scans([], now=CLAM_NOW, cache_path=cache, key="k", voices=[self.voice])
            clam.assert_called_once()

    def test_clamav_verdicts_list_or_reject_a_voice(self):
        clean, bad, partial = (dict(mirror.voice_record(dict(neural(), name=name)),
                                    clamav={"result": result, "signatures": signatures})
                               for name, result, signatures in (
                                   (neural()["name"], "clean", []), ("bad", "infected", ["Win.Trojan.X"]),
                                   ("partial", "incomplete", ["Heuristics.Limits.Exceeded.MaxFileSize"])))
        with tempfile.TemporaryDirectory() as out:
            rejected = mirror.write_voice_packs(out, [clean, bad, partial])
            with open(os.path.join(out, mirror.VOICES_FILE), encoding="utf-8") as f:
                listed = json.load(f)
        self.assertEqual([clean["addonId"]], [row["addonId"] for row in listed])
        self.assertEqual([("bad", "ClamAV: Win.Trojan.X")],
                         [(row["addonId"], row["reason"]) for row in rejected])


def loadVoices():
    spec = importlib.util.spec_from_file_location("serrebiVoicesUnderTest", VOICES_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HelperVoiceTests(unittest.TestCase):
    def setUp(self):
        self.module = loadVoices()

    def test_only_https_add_on_rows_without_a_hash_are_voices(self):
        row = mirror.voice_record(neural())
        self.assertTrue(self.module.validVoiceRow(row))
        self.assertFalse(self.module.validVoiceRow(dict(row, sha256=SHA)))
        self.assertFalse(self.module.validVoiceRow(dict(row, URL="http://nvda.ru/x.nvda-addon")))
        self.assertFalse(self.module.validVoiceRow(dict(row, URL="https://nvda.ru/x.exe")))

    def test_rows_follow_nvdas_available_filters(self):
        key = types.SimpleNamespace(AVAILABLE="available")
        status = types.SimpleNamespace(
            _StatusFilterKey=key, _statusFilters={"available": {"ok"}},
            getStatus=lambda model, _key: model.state)
        channels = types.SimpleNamespace(_channelFilters={"all": {"stable"}})
        lists = types.SimpleNamespace(AddonListItemVM=lambda model, status: (model.name, status))
        store = types.SimpleNamespace(_filterChannelKey="all", _filterByEnabledKey=lambda model: True)
        packs = self.module.VoicePacks()
        packs.models = [types.SimpleNamespace(name=name, state=state, channel=channel)
                        for name, state, channel in (("a", "ok", "stable"), ("b", "hidden", "stable"),
                                                     ("c", "ok", "beta"))]
        self.assertEqual([("a", "ok")], packs.rows(store, lists, status, channels))

    def test_the_checksum_is_skipped_only_for_listed_voice_links(self):
        class Downloader:
            @staticmethod
            def _checkChecksum(path, data):
                return False
        network = types.ModuleType("addonStore.network")
        network.AddonFileDownloader = Downloader
        plugin = types.SimpleNamespace(_sourceSupportPatches=[])
        packs = self.module.VoicePacks()
        packs.urls = frozenset({URL})
        with mock.patch.dict(sys.modules, {"addonStore.network": network}):
            packs.patchChecksum(plugin)
        voice = types.SimpleNamespace(sha256="", URL=URL)
        self.assertTrue(Downloader()._checkChecksum("f", voice))
        self.assertFalse(Downloader()._checkChecksum("f", types.SimpleNamespace(sha256="", URL="https://x/y")))
        self.assertFalse(Downloader()._checkChecksum("f", types.SimpleNamespace(sha256=SHA, URL=URL)))
        owner, name, original, _replacement = plugin._sourceSupportPatches[0]
        setattr(owner, name, original)
        self.assertFalse(Downloader()._checkChecksum("f", voice))


if __name__ == "__main__":
    unittest.main()
