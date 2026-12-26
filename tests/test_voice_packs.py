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
import zipfile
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
        # The build's own clamscan must never turn a test into a real download.
        for patcher in (mock.patch.object(mirror.time, "sleep"),
                        mock.patch.dict(os.environ, {"MIRROR_CLAMSCAN": ""})):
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


class VoiceDownloadTests(unittest.TestCase):
    def setUp(self):
        self.voice = mirror.voice_record(neural())
        self.scanned = []
        self.downloads = 0
        self.stdout, self.code = "", 0
        self.manifest = ('name = NeuralVoices-voice-Shruti\nversion = 6.0.70000\n'
                         'minimumNVDAVersion = 2023.1\nlastTestedNVDAVersion = 2026.1\n')
        for patcher in (mock.patch.object(mirror.time, "sleep"),
                        mock.patch.object(mirror, "urlopen", side_effect=self.download),
                        mock.patch("subprocess.run", side_effect=self.clamd)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def download(self, request, timeout):
        self.downloads += 1
        self.requested = request.full_url
        bundle = io.BytesIO()
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr("manifest.ini", self.manifest)
        return io.BytesIO(bundle.getvalue())

    def clamd(self, args, **_kwargs):
        if args[1] == "--version":
            return types.SimpleNamespace(stdout=CLAM_VERSION + "\n", returncode=0)
        self.scanned.append((args[-1], os.path.exists(args[-1])))
        self.scan_args = args
        return types.SimpleNamespace(stdout=self.stdout.replace("PATH", args[-1]), returncode=self.code)

    def fetch(self, cache, now=None):
        return mirror.clamav_voice_scans([self.voice], cache, now or CLAM_NOW, clamscan="clamscan")

    def test_a_voice_is_downloaded_hashed_read_scanned_and_deleted_once(self):
        cache = {}
        self.assertTrue(self.fetch(cache))
        [(path, existed)] = self.scanned
        self.assertTrue(existed)
        self.assertFalse(os.path.exists(path))
        record = cache[URL]
        self.assertEqual(("clean", "28198", "NeuralVoices-voice-Shruti", "6.0.70000", "2026.1"),
                         (record["result"], record["database"], record["manifest_name"],
                          record["manifest_version"], record["manifest_last_tested"]))
        self.assertEqual(64, len(record["sha256"]))
        # clamscan has no clamd.conf: the limits ride on its command line.
        self.assertIn("--max-filesize=4000M", self.scan_args)
        self.assertIn("--detect-pua=yes", self.scan_args)
        self.assertFalse(self.fetch(cache))
        self.assertEqual(1, self.downloads)

    def test_a_voice_address_with_spaces_or_accents_is_encoded(self):
        cache = {}
        self.voice["URL"] = "https://nvda.ru/file/french Belgian/Letícia.nvda-addon"
        self.assertTrue(self.fetch(cache))
        self.assertEqual("https://nvda.ru/file/french%20Belgian/Let%C3%ADcia.nvda-addon", self.requested)
        self.assertEqual("clean", cache[self.voice["URL"]]["result"])

    def test_truncated_voice_waits_for_retry_without_a_scan(self):
        response = io.BytesIO(b"partial")
        response.length = 5
        cache = {}
        with mock.patch.object(mirror, "urlopen", return_value=response):
            self.fetch(cache)
        self.assertEqual(CLAM_NOW, cache[URL]["failed"])
        self.assertFalse(self.scanned)
        self.assertFalse(self.fetch(cache))

    def test_two_names_for_one_voice_download_only_once(self):
        alias = dict(self.voice, addonId="alias")
        mirror.clamav_voice_scans([self.voice, alias], {}, CLAM_NOW, clamscan="clamscan")
        self.assertEqual(1, self.downloads)

    def test_a_new_version_is_downloaded_again(self):
        cache = {}
        self.fetch(cache)
        self.voice["addonVersionName"] = "6.1"
        self.fetch(cache)
        self.assertEqual(2, self.downloads)
        self.assertEqual("6.1", cache[URL]["version"])

    def test_a_threat_is_infected_and_a_limit_is_only_incomplete(self):
        self.code = 1
        for stdout, result in (("PATH: Win.Trojan.Agent-1 FOUND\n", "infected"),
                               ("PATH: Heuristics.Limits.Exceeded.MaxFileSize FOUND\n", "incomplete")):
            with self.subTest(result=result):
                self.stdout, cache = stdout, {}
                self.fetch(cache)
                self.assertEqual(result, cache[URL]["result"])

    def test_stale_signatures_scan_nothing(self):
        self.assertFalse(self.fetch({}, CLAM_NOW + mirror.CLAMAV_MAX_DB_AGE_SECONDS))
        self.assertEqual(0, self.downloads)

    def test_the_build_never_downloads_a_voice(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(mirror, "clamav_voice_scans") as clam, \
                mock.patch.object(mirror, "_vt_request", return_value=(404, None)):
            mirror.virustotal_scans([], now=CLAM_NOW, cache_path=os.path.join(folder, "vt.json"),
                                    key="k", voices=[self.voice])
        clam.assert_not_called()
        self.assertEqual(0, self.downloads)

    def test_the_worker_downloads_the_queue_and_saves_each_record(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.dict(os.environ, {"MIRROR_CLAMSCAN": "clamscan"}):
            queue, saved = os.path.join(folder, "queue.json"), os.path.join(folder, "downloads.json")
            mirror.write_voice_queue([self.voice], queue)
            mirror.download_voices(now=CLAM_NOW, queue_path=queue, downloads_path=saved,
                                   vt_cache_path=os.path.join(folder, "vt.json"))
            with open(saved, encoding="utf-8") as f:
                self.assertEqual("clean", json.load(f)[URL]["result"])
            mirror.download_voices(now=CLAM_NOW, queue_path=queue, downloads_path=saved,
                                   vt_cache_path=os.path.join(folder, "vt.json"))
        self.assertEqual(1, self.downloads)

    def test_virustotal_looks_up_the_bytes_we_downloaded(self):
        cache = {}
        self.fetch(cache)
        ours = cache[URL]["sha256"]
        calls = []
        stats = {"data": {"attributes": {"last_analysis_stats": {"malicious": 0, "harmless": 60}}}}
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(
                mirror, "_vt_request", side_effect=lambda path, key, data=None: calls.append(path) or (200, stats)):
            vt = os.path.join(folder, "vt.json")
            with open(os.path.join(folder, "voiceDownloads.json"), "w", encoding="utf-8") as f:
                json.dump(cache, f)
            mirror.virustotal_scans([], now=CLAM_NOW, cache_path=vt, key="k", voices=[self.voice])
        self.assertEqual([f"files/{ours}"], calls)
        self.assertEqual(f"https://www.virustotal.com/gui/file/{ours}", self.voice["vtScanUrl"])

    def test_clamav_verdicts_list_or_reject_a_voice(self):
        clean, bad, partial = (dict(mirror.voice_record(dict(neural(), name=name)),
                                    clamav={"result": result, "signatures": signatures},
                                    _download={"sha256": SHA})
                               for name, result, signatures in (
                                   (neural()["name"], "clean", []), ("bad", "infected", ["Win.Trojan.X"]),
                                   ("partial", "incomplete", ["Heuristics.Limits.Exceeded.MaxFileSize"])))
        with tempfile.TemporaryDirectory() as out:
            rejected = mirror.write_voice_packs(out, [clean, bad, partial])
            with open(os.path.join(out, mirror.VOICES_FILE), encoding="utf-8") as f:
                listed = json.load(f)
        self.assertEqual([clean["addonId"]], [row["addonId"] for row in listed])
        self.assertNotIn("_download", listed[0])
        self.assertEqual([("bad", "ClamAV: Win.Trojan.X")],
                         [(row["addonId"], row["reason"]) for row in rejected])

    def test_safe_downloaded_voices_become_catalog_rows_from_their_manifest(self):
        cache = {}
        self.fetch(cache)
        mirror.attach_voice_scans([self.voice], {}, cache)
        waiting = mirror.voice_record(dict(neural(), name="later", download_url="https://nvda.ru/l.nvda-addon"))
        taken = mirror.voice_record(dict(neural(), name="clock", download_url="https://nvda.ru/c.nvda-addon"))
        taken.update(clamav={"result": "clean"}, _download={"sha256": SHA, "manifest_name": "clock"})
        [row] = mirror.voice_catalog_rows([self.voice, waiting, taken], {"clock"})
        self.assertEqual(("NeuralVoices-voice-Shruti", "6.0.70000", cache[URL]["sha256"]),
                         (row["addonId"], row["addonVersionName"], row["sha256"]))
        self.assertEqual({"major": 2023, "minor": 1, "patch": 0}, row["minNVDAVersion"])
        self.assertEqual({"major": 2026, "minor": 1, "patch": 0}, row["lastTestedVersion"])
        self.assertEqual(mirror.VOICE_SOURCE_LABEL, row["storeSource"])
        self.assertFalse({"engine", "driver", "gender", "_download", "scannedSha256"} & set(row))
        # voices.json keeps sha256 "" for older helpers and names the scanned bytes.
        self.assertEqual(("", cache[URL]["sha256"]), (self.voice["sha256"], self.voice["scannedSha256"]))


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

    def test_catalog_voices_lead_and_hide_their_voices_json_copies(self):
        status = types.SimpleNamespace(
            _StatusFilterKey=types.SimpleNamespace(AVAILABLE="available"), _statusFilters={"available": {"ok"}},
            getStatus=lambda model, _key: "ok")
        channels = types.SimpleNamespace(_channelFilters={"all": {"stable"}})
        lists = types.SimpleNamespace(AddonListItemVM=lambda model, status: types.SimpleNamespace(model=model))

        def model(name, url, source=""):
            found = types.SimpleNamespace(name=name, URL=url, channel="stable")
            if source:
                setattr(found, self.module.MODEL_SOURCE_ATTRIBUTE, source)
            return found
        voice = model("v", "https://nvda.ru/v.nvda-addon", mirror.VOICE_SOURCE_LABEL)
        hidden = model("h", "https://nvda.ru/h.nvda-addon", mirror.VOICE_SOURCE_LABEL)
        addon = model("clock", "https://example.invalid/clock.nvda-addon", "GitHub release")
        store = types.SimpleNamespace(_filterChannelKey="all", _filterByEnabledKey=lambda model: True,
                                      _availableAddons={"stable": {"v": voice, "h": hidden, "clock": addon}})
        packs = self.module.VoicePacks()
        packs.models = [model("v-json", voice.URL), model("h-json", hidden.URL),
                        model("new", "https://nvda.ru/new.nvda-addon")]
        # Search left only "v" and the add-on in NVDA's own rows.
        catalogRows = [types.SimpleNamespace(model=voice), types.SimpleNamespace(model=addon)]
        self.assertEqual(["v", "new"], [item.model.name for item in
                                        packs.rows(store, lists, status, channels, catalogRows)])
        self.assertEqual([True, False], [packs.isCatalogVoice(m) for m in (voice, addon)])

    def test_voice_rows_are_merged_into_nvdas_catalog_once(self):
        voice = {"addonId": "NeuralVoices-voice-Aria", "channel": "stable", "storeSource": mirror.VOICE_SOURCE_LABEL}
        addon = {"addonId": "clock", "channel": "stable", "storeSource": "GitHub release"}
        catalog = json.dumps([addon]).encode()
        voices = json.dumps([voice, dict(addon, addonId="CLOCK"), dict(voice, storeSource="other")]).encode()
        merged = json.loads(self.module.mergeVoiceCatalog(catalog, voices))
        self.assertEqual([addon, voice], merged)
        self.assertIs(catalog, self.module.mergeVoiceCatalog(catalog, b"{}"))
        self.assertIs(catalog, self.module.mergeVoiceCatalog(catalog, json.dumps([dict(addon)]).encode()))

    def test_a_voice_pack_from_any_source_is_a_voice_and_hides_its_copy(self):
        status = types.SimpleNamespace(
            _StatusFilterKey=types.SimpleNamespace(AVAILABLE="available"), _statusFilters={"available": {"ok"}},
            getStatus=lambda model, _key: "ok")
        channels = types.SimpleNamespace(_channelFilters={"all": {"stable"}})
        lists = types.SimpleNamespace(AddonListItemVM=lambda model, status: types.SimpleNamespace(model=model))
        github = types.SimpleNamespace(addonId="RHVoice-voice-English-Slt", URL="https://github.com/x/slt.nvda-addon",
                                       channel="stable")
        setattr(github, self.module.MODEL_SOURCE_ATTRIBUTE, "GitHub author release")
        clock = types.SimpleNamespace(addonId="clock", URL="https://example.invalid/c.nvda-addon", channel="stable")
        self.assertEqual([True, False], [self.module.VoicePacks.isCatalogVoice(m) for m in (github, clock)])
        packs = self.module.VoicePacks()
        packs.models = [types.SimpleNamespace(addonId="RHVoice-voice-English-SLT", URL="https://nvda.ru/slt.nvda-addon",
                                              channel="stable")]
        store = types.SimpleNamespace(_filterChannelKey="all", _filterByEnabledKey=lambda model: True,
                                      _availableAddons={"stable": {"slt": github, "clock": clock}})
        rows = packs.rows(store, lists, status, channels,
                          [types.SimpleNamespace(model=github), types.SimpleNamespace(model=clock)])
        self.assertEqual([github], [item.model for item in rows])

    def test_the_helper_matches_the_mirrors_voice_ids(self):
        self.assertEqual(mirror._VOICE_PREFIX.pattern, self.module.VOICE_ID.pattern)

    def test_the_helper_names_the_mirrors_voice_source(self):
        self.assertEqual(mirror.VOICE_SOURCE_LABEL, self.module.VOICE_SOURCE)
        plugin = (VOICES_PATH.parent / "addonStoreMirror.py").read_text(encoding="utf-8")
        self.assertIn(f'MODEL_SOURCE_ATTRIBUTE = "{self.module.MODEL_SOURCE_ATTRIBUTE}"', plugin)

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

    def test_a_voice_must_match_the_bytes_the_mirror_scanned(self):
        """A file replaced on nvda.ru after its scan is refused."""
        class Downloader:
            @staticmethod
            def _checkChecksum(path, data):
                return False
        network = types.ModuleType("addonStore.network")
        network.AddonFileDownloader = Downloader
        packs = self.module.VoicePacks()
        packs.urls = frozenset({URL, "https://nvda.ru/old.nvda-addon"})
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "voice.nvda-addon")
            with open(path, "wb") as f:
                f.write(b"scanned bytes")
            import hashlib
            packs.hashes = {URL: hashlib.sha256(b"scanned bytes").hexdigest()}
            with mock.patch.dict(sys.modules, {"addonStore.network": network}):
                packs.patchChecksum(types.SimpleNamespace(_sourceSupportPatches=[]))
            check = Downloader()._checkChecksum
            self.assertTrue(check(path, types.SimpleNamespace(sha256="", URL=URL)))
            with open(path, "wb") as f:
                f.write(b"replaced after the scan")
            self.assertFalse(check(path, types.SimpleNamespace(sha256="", URL=URL)))
            # A row from a mirror that gave no hash still installs, as before.
            self.assertTrue(check(path, types.SimpleNamespace(sha256="", URL="https://nvda.ru/old.nvda-addon")))

    def test_only_a_real_scanned_hash_is_kept(self):
        self.assertEqual(SHA, self.module.scannedHash({"scannedSha256": SHA.upper()}))
        for value in (None, "", "abc", "z" * 64):
            self.assertEqual("", self.module.scannedHash({"scannedSha256": value}))


if __name__ == "__main__":
    unittest.main()
