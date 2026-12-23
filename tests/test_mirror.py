import json
import io
import http.client
import os
import re
import tempfile
import unittest
import zipfile
from unittest import mock
from urllib.error import HTTPError

import mirror
from tests import nvda_contract


def setUpModule():
    # Pinned lookups record their last verified answer; keep tests off the
    # real cache.
    directory = unittest.enterModuleContext(tempfile.TemporaryDirectory())
    unittest.enterModuleContext(mock.patch.object(
        mirror, "PINNED_STATE_PATH", os.path.join(directory, "pinnedState.json")))


def httpError(url, code, message):
    """Build an HTTPError without leaking its response body.

    urllib gives an HTTPError a file-like body even when none is supplied, and
    that body warns (ResourceWarning) when it is garbage collected unclosed.
    The mirror only ever reads .code, so close it up front.
    """
    error = HTTPError(url, code, message, None, None)
    error.close()
    return error


class FakeHTTPResponse:
    """Minimal urlopen() result: the body and headers the mirror reads."""

    def __init__(self, body=b"[]", headers=None):
        self._body = body
        self.headers = headers or {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class PinnedVersionTests(unittest.TestCase):
    def test_newer_asset_version_wins_over_stale_manifest(self):
        self.assertEqual(
            "2.0.0",
            mirror._select_pinned_version(
                "1.5.0",
                "pantheraspeech-2.0.0.nvda-addon",
                "pantheraspeech/v2.0.0",
            ),
        )

    def test_manifest_spelling_is_kept_when_versions_match(self):
        self.assertEqual(
            "19.1.3-RS",
            mirror._select_pinned_version(
                "19.1.3-RS",
                "Eloquence-19.1.3-RS.nvda-addon",
                "v19.1.3-RS",
            ),
        )


class PinnedCompletenessTests(unittest.TestCase):
    def test_failed_pin_stops_incomplete_publication(self):
        config = {
            "pinned": [
                {"repo": "example/good", "addon_id": "good"},
                {"repo": "example/bad", "addon_id": "bad"},
            ]
        }
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "pinned.json")
            with open(path, "w", encoding="utf-8") as config_file:
                json.dump(config, config_file)

            def fetch(spec, repo, addon_id):
                if repo == "example/bad":
                    raise RuntimeError("release unavailable")
                return [{"name": addon_id}]

            with mock.patch.object(mirror, "_fetch_one_pinned", side_effect=fetch):
                with self.assertRaisesRegex(
                    RuntimeError,
                    "refusing to publish an incomplete pinned add-on set",
                ):
                    mirror.fetch_pinned(path)

    def test_failed_optional_pin_is_skipped(self):
        # A fork pinned beside the original: losing it for one build loses
        # only that fork, so it must not stop every other add-on publishing.
        config = {
            "pinned": [
                {"repo": "example/good", "addon_id": "good"},
                {"repo": "example/fork", "addon_id": "fork", "optional": True},
            ]
        }
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "pinned.json")
            with open(path, "w", encoding="utf-8") as config_file:
                json.dump(config, config_file)

            def fetch(spec, repo, addon_id):
                if repo == "example/fork":
                    raise RuntimeError("release unavailable")
                return [{"name": addon_id}]

            with mock.patch.object(mirror, "_fetch_one_pinned", side_effect=fetch), \
                    mock.patch.object(mirror, "log"):
                self.assertEqual([{"name": "good"}], mirror.fetch_pinned(path))


class PinnedConfigurationTests(unittest.TestCase):
    def test_klatter_community_variant_is_a_unique_optional_fork_pin(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "pinned.json",
        )
        with open(path, "r", encoding="utf-8") as config_file:
            pinned = json.load(config_file)["pinned"]

        [entry] = [entry for entry in pinned
                   if entry.get("repo") == "kaveinthran/klatter"]
        self.assertEqual("klatter-*.nvda-addon", entry["asset_glob"])
        self.assertEqual("kaveinthran-klatter", entry["addon_id"])
        self.assertEqual("include", entry["fork_policy"])
        self.assertTrue(entry["optional"])
        self.assertEqual("MIT", entry["license"])
        self.assertNotIn("min_nvda_version", entry)
        self.assertNotIn("last_tested_nvda_version", entry)

    def test_klatter_pin_selects_versioned_asset_repacks_id_and_installs(self):
        original = io.BytesIO()
        with zipfile.ZipFile(original, "w") as archive:
            archive.writestr(
                "manifest.ini",
                "name = klatter\nsummary = Klatter\nauthor = Saqib Shaikh\n"
                "version = 2026.1116.2\nminimumNVDAVersion = 2026.1\n"
                "lastTestedNVDAVersion = 2026.2\n",
            )
            archive.writestr("synthDrivers/klatter/klatter.dll", b"test DLL")
        releases = [{
            "prerelease": False,
            "tag_name": "upstream-0123456789abcdef0123456789abcdef01234567",
            "name": "Klatter community build",
            "assets": [
                {"name": "klatter.nvda-addon", "browser_download_url": "https://example.invalid/alias"},
                {"name": "klatter-2026.1116.2.nvda-addon", "browser_download_url": "https://example.invalid/versioned"},
            ],
        }]
        spec = {
            "asset_glob": "klatter-*.nvda-addon",
            "fork_policy": "include",
            "channel": "stable",
        }
        with mock.patch.object(mirror, "http_get", return_value=json.dumps(releases).encode("utf-8")), \
                mock.patch.object(mirror, "cached_pinned_bundle", return_value=original.getvalue()) as cached:
            [entry] = mirror._fetch_one_pinned(spec, "kaveinthran/klatter", "kaveinthran-klatter")

        self.assertEqual("https://example.invalid/versioned", cached.call_args.args[0]["browser_download_url"])
        self.assertEqual("2026.1116.2", entry["version"])
        self.assertEqual("kaveinthran-klatter", entry["name"])
        with zipfile.ZipFile(io.BytesIO(entry["_patched_bytes"])) as archive:
            manifest = archive.read("manifest.ini").decode("utf-8")
        self.assertEqual("kaveinthran-klatter", mirror._manifest_name(manifest))
        self.assertEqual("2026.1116.2", mirror._manifest_value(manifest, "version"))

        row = mirror.transform(entry, entry["sha256"])
        self.assertEqual("kaveinthran-klatter", row["addonId"])
        self.assertEqual("2026.1116.2", row["addonVersionName"])
        self.assertEqual({"major": 2026, "minor": 1116, "patch": 2}, row["addonVersionNumber"])
        installed = nvda_contract.install_from_store(
            row, entry["_patched_bytes"], (2026, 2, 0), (2026, 1, 0),
        )
        self.assertEqual("kaveinthran-klatter", installed["name"])

    def test_klattara_community_variant_is_a_unique_optional_fork_pin(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "pinned.json",
        )
        with open(path, "r", encoding="utf-8") as config_file:
            pinned = json.load(config_file)["pinned"]

        [entry] = [entry for entry in pinned
                   if entry.get("repo") == "kaveinthran/Klattara"]
        self.assertEqual("klattara-*.nvda-addon", entry["asset_glob"])
        self.assertEqual("kaveinthran-klattara", entry["addon_id"])
        self.assertEqual("include", entry["fork_policy"])
        self.assertTrue(entry["optional"])
        self.assertEqual("MIT", entry["license"])
        self.assertNotIn("min_nvda_version", entry)
        self.assertNotIn("last_tested_nvda_version", entry)

    def test_klattara_pin_selects_versioned_asset_repacks_id_and_installs(self):
        original = io.BytesIO()
        with zipfile.ZipFile(original, "w") as archive:
            archive.writestr(
                "manifest.ini",
                "name = klattara\nsummary = Klattara\nauthor = RetroBunn\n"
                "version = 2026.1116.1\nminimumNVDAVersion = 2025.1\n"
                "lastTestedNVDAVersion = 2026.2\n",
            )
            archive.writestr("synthDrivers/klattara/__init__.py", b"# driver\n")
            archive.writestr("synthDrivers/klattara/x64/klattara.dll", b"x64 DLL")
            archive.writestr("synthDrivers/klattara/x86/klattara.dll", b"x86 DLL")
            archive.writestr("LICENSE", b"MIT licence\n")
            archive.writestr("THIRD-PARTY-NOTICES.txt", b"third-party notices\n")
        releases = [{
            "prerelease": False,
            "tag_name": "upstream-0123456789abcdef0123456789abcdef01234567",
            "name": "Klattara community build",
            "assets": [
                {"name": "klattara.nvda-addon", "browser_download_url": "https://example.invalid/alias"},
                {"name": "klattara-2026.1116.1.nvda-addon", "browser_download_url": "https://example.invalid/versioned"},
            ],
        }]
        spec = {
            "asset_glob": "klattara-*.nvda-addon",
            "fork_policy": "include",
            "channel": "stable",
        }
        with mock.patch.object(mirror, "http_get", return_value=json.dumps(releases).encode("utf-8")), \
                mock.patch.object(mirror, "cached_pinned_bundle", return_value=original.getvalue()) as cached:
            [entry] = mirror._fetch_one_pinned(spec, "kaveinthran/Klattara", "kaveinthran-klattara")

        self.assertEqual("https://example.invalid/versioned", cached.call_args.args[0]["browser_download_url"])
        self.assertEqual("2026.1116.1", entry["version"])
        self.assertEqual("kaveinthran-klattara", entry["name"])
        with zipfile.ZipFile(io.BytesIO(entry["_patched_bytes"])) as archive:
            self.assertEqual(set(archive.namelist()), {
                "manifest.ini", "synthDrivers/klattara/__init__.py",
                "synthDrivers/klattara/x64/klattara.dll", "synthDrivers/klattara/x86/klattara.dll",
                "LICENSE", "THIRD-PARTY-NOTICES.txt",
            })
            manifest = archive.read("manifest.ini").decode("utf-8")
            self.assertEqual(b"x64 DLL", archive.read("synthDrivers/klattara/x64/klattara.dll"))
            self.assertEqual(b"x86 DLL", archive.read("synthDrivers/klattara/x86/klattara.dll"))
            self.assertEqual(b"MIT licence\n", archive.read("LICENSE"))
            self.assertEqual(b"third-party notices\n", archive.read("THIRD-PARTY-NOTICES.txt"))
        self.assertEqual("kaveinthran-klattara", mirror._manifest_name(manifest))
        self.assertEqual("2026.1116.1", mirror._manifest_value(manifest, "version"))

        row = mirror.transform(entry, entry["sha256"])
        self.assertEqual("kaveinthran-klattara", row["addonId"])
        self.assertEqual("2026.1116.1", row["addonVersionName"])
        self.assertEqual({"major": 2026, "minor": 1116, "patch": 1}, row["addonVersionNumber"])
        self.assertEqual({"major": 2025, "minor": 1, "patch": 0}, row["minNVDAVersion"])
        self.assertEqual({"major": 2026, "minor": 2, "patch": 0}, row["lastTestedVersion"])
        installed = nvda_contract.install_from_store(
            row, entry["_patched_bytes"], (2026, 2, 0), (2025, 1, 0),
        )
        self.assertEqual("kaveinthran-klattara", installed["name"])
        installed_at_floor = nvda_contract.install_from_store(
            row, entry["_patched_bytes"], (2025, 1, 0), (2025, 1, 0),
        )
        self.assertEqual("kaveinthran-klattara", installed_at_floor["name"])

    def test_unigramplus_original_is_pinned(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "pinned.json",
        )
        with open(path, "r", encoding="utf-8") as config_file:
            pinned = json.load(config_file)["pinned"]

        [entry] = [entry for entry in pinned
                   if entry.get("repo") == "Kostya-Gladkiy/UnigramPlus"]
        self.assertEqual("*.nvda-addon", entry["asset_glob"])
        self.assertEqual("unigramPlus", entry["addon_id"])
        self.assertEqual("stable", entry["channel"])
        self.assertFalse(entry.get("optional"))

    def test_pin_selects_newest_version_not_newest_created_release(self):
        # UnigramPlus 6.0.0 was drafted in 2024 and only published in 2026,
        # so GitHub lists the older 5.3.0 release first.
        original = io.BytesIO()
        with zipfile.ZipFile(original, "w") as archive:
            archive.writestr(
                "manifest.ini",
                "name = unigramPlus\nsummary = UnigramPlus\n"
                "author = Kostya Gladkiy\nversion = 6.0.0\n"
                "minimumNVDAVersion = 2021.2\nlastTestedNVDAVersion = 2026.2\n",
            )
        releases = [
            {
                "prerelease": False, "tag_name": "5.3.0", "name": "5.3.0",
                "published_at": "2025-04-06T20:01:39Z",
                "assets": [{"name": "unigramPlus-5.3.0.nvda-addon",
                            "browser_download_url": "https://example.invalid/old"}],
            },
            {
                "prerelease": True, "tag_name": "9.9.0", "name": "9.9.0",
                "published_at": "2026-12-01T00:00:00Z",
                "assets": [{"name": "unigramPlus-9.9.0.nvda-addon",
                            "browser_download_url": "https://example.invalid/pre"}],
            },
            {
                "prerelease": False, "tag_name": "6.0.0", "name": "6.0.0",
                "published_at": "2026-11-30T18:33:02Z",
                "assets": [{"name": "unigramPlus-6.0.0.nvda-addon",
                            "browser_download_url": "https://example.invalid/new"}],
            },
        ]
        spec = {"asset_glob": "*.nvda-addon", "channel": "stable"}
        with mock.patch.object(mirror, "http_get", return_value=json.dumps(releases).encode("utf-8")), \
                mock.patch.object(mirror, "_github_repository_fork_parent", return_value=None), \
                mock.patch.object(mirror, "cached_pinned_bundle", return_value=original.getvalue()) as cached:
            [entry] = mirror._fetch_one_pinned(spec, "Kostya-Gladkiy/UnigramPlus", "unigramPlus")

        self.assertEqual("https://example.invalid/new", cached.call_args.args[0]["browser_download_url"])
        self.assertEqual("6.0.0", entry["version"])
        self.assertEqual("unigramPlus", entry["name"])

    def test_serrebi_helper_and_log_collector_are_pinned(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "pinned.json",
        )
        with open(path, "r", encoding="utf-8") as config_file:
            pinned = json.load(config_file)["pinned"]

        configured = {
            (entry.get("repo"), entry.get("addon_id"))
            for entry in pinned
        }
        self.assertIn(
            ("serrebi/nvda-addon-mirror", "addonStoreMirror"),
            configured,
        )
        self.assertIn(
            ("serrebi/logCollector", "logCollectorAndFixesFromSerrebi"),
            configured,
        )
        for entry in pinned:
            if entry.get("repo", "").startswith("serrebi/"):
                with self.subTest(repo=entry.get("repo")):
                    self.assertEqual("forgejo", entry.get("host"))

    def test_all_eloquence_variants_have_unique_ids_and_names(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "pinned.json",
        )
        with open(path, "r", encoding="utf-8") as config_file:
            pinned = json.load(config_file)["pinned"]

        eloquence = [
            entry for entry in pinned
            if "eloquence" in entry.get("repo", "").casefold()
        ]
        self.assertEqual(3, len(eloquence))
        self.assertEqual(3, len({entry["repo"].casefold() for entry in eloquence}))
        self.assertEqual(3, len({entry["addon_id"].casefold() for entry in eloquence}))
        self.assertEqual(3, len({entry["summary"].casefold() for entry in eloquence}))

        by_repo = {entry["repo"]: entry for entry in eloquence}
        self.assertEqual("include", by_repo["Nick6489/Eloquence64RS"]["fork_policy"])

class NvdaReleaseMetadataTests(unittest.TestCase):
    @staticmethod
    def _entry(version, back_compat=(2026, 1, 0), experimental=False):
        entry = {
            "apiVer": dict(zip(("major", "minor", "patch"), version)),
            "backCompatTo": dict(
                zip(("major", "minor", "patch"), back_compat)
            ),
        }
        if experimental:
            entry["experimental"] = True
        return entry

    def test_new_versions_are_added_without_pruning_experimental(self):
        entries = [
            # No NVDA before 2025.1 can be pointed at a mirror: 2023.2 through
            # 2024.4 hardcode the store address.
            self._entry((2023, 3, 0)),
            self._entry((2024, 4, 2)),
            self._entry((2025, 3, 3)),
            self._entry((2026, 1, 1)),
            self._entry((2026, 2, 0)),
            self._entry((2026, 3, 0), experimental=True),
            self._entry((2027, 1, 0)),
        ]
        self.assertEqual(
            [
                "2027.1.0",
                "2026.3.0",
                "2026.2.0",
                "2026.1.1",
                "2025.3.3",
            ],
            mirror.published_nvda_api_versions(entries),
        )

    def test_a_newly_listed_patch_does_not_retire_the_release_before_it(self):
        # NV Access listed 2026.3.1 while it was still a release candidate.
        # Dropping 2026.3.0 then gave every stable NVDA user a 404 and an
        # Add-on Store error, because NVDA requests its exact patch version.
        entries = [
            self._entry((2026, 3, 0)),
            self._entry((2026, 3, 1)),
        ]
        self.assertEqual(
            ["2026.3.1", "2026.3.0"],
            mirror.published_nvda_api_versions(entries),
        )

    def test_older_years_keep_only_their_newest_patch(self):
        entries = [
            self._entry((2025, 3, 2)),
            self._entry((2025, 3, 3)),
            self._entry((2026, 1, 0)),
            self._entry((2027, 1, 0)),
        ]
        self.assertEqual(
            ["2027.1.0", "2026.1.0", "2025.3.3"],
            mirror.published_nvda_api_versions(entries, years_in_full=2),
        )

    def test_older_years_keep_only_their_newest_line(self):
        # Most users sit on the current and previous year; those keep every
        # line. Anything older keeps one file, not one per line.
        entries = [
            self._entry((2025, 1, 0)),
            self._entry((2025, 2, 0)),
            self._entry((2025, 3, 3)),
            self._entry((2026, 1, 1)),
            self._entry((2026, 2, 0)),
            self._entry((2026, 3, 0)),
            self._entry((2027, 1, 0)),
        ]
        self.assertEqual(
            ["2027.1.0", "2026.3.0", "2026.2.0", "2026.1.1", "2025.3.3"],
            mirror.published_nvda_api_versions(entries, years_in_full=2),
        )
        # No size budget since leaving GitHub Pages: the default keeps all.
        self.assertEqual(7, len(mirror.published_nvda_api_versions(entries)))

    def test_retention_is_ranked_by_releases_not_the_calendar(self):
        # A build running early in a new year, before that year has shipped
        # anything, must not retire the year everyone is still on.
        entries = [
            self._entry((2025, 1, 0)),
            self._entry((2025, 3, 3)),
            self._entry((2026, 1, 0)),
            self._entry((2026, 3, 0)),
        ]
        self.assertEqual(
            ["2026.3.0", "2026.1.0", "2025.3.3", "2025.1.0"],
            mirror.published_nvda_api_versions(entries, years_in_full=2),
        )

    def test_pruning_can_be_disabled_for_a_one_off_build(self):
        entries = [
            self._entry((2025, 1, 0)),
            self._entry((2025, 3, 3)),
            self._entry((2026, 1, 0)),
            self._entry((2027, 1, 0)),
        ]
        self.assertEqual(
            ["2027.1.0", "2026.1.0", "2025.3.3", "2025.1.0"],
            mirror.published_nvda_api_versions(entries, years_in_full=0),
        )

    def test_the_store_floor_is_still_the_oldest_thing_considered(self):
        # Nothing before 2025.1 can be pointed at a mirror at all, so those
        # must never be published no matter how retention is configured.
        entries = [self._entry((2024, 4, 2)), self._entry((2025, 1, 0))]
        self.assertEqual(
            ["2025.1.0"],
            mirror.published_nvda_api_versions(entries, years_in_full=0),
        )

    def test_bundled_api_versions_include_nvda_2026_2(self):
        versions = mirror.load_nvda_api_versions()
        self.assertEqual((2026, 1, 0), versions["2026.2.0"])

    def test_scheduled_refresh_prefers_live_datastore_metadata(self):
        bundled = [self._entry((2026, 2, 0), back_compat=(2025, 1, 0))]
        live = [self._entry((2026, 2, 0)), self._entry((2027, 1, 0))]
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "nvdaAPIVersions.json")
            with open(path, "w", encoding="utf-8") as metadata_file:
                json.dump(bundled, metadata_file)
            with mock.patch.object(
                mirror,
                "http_get_json",
                return_value=live,
            ) as fetch:
                entries = mirror.load_nvda_api_version_entries(
                    path=path,
                    refresh=True,
                )
        self.assertEqual(
            ["2027.1.0", "2026.2.0"],
            mirror.published_nvda_api_versions(entries),
        )
        self.assertEqual(
            (2026, 1, 0),
            mirror.nvda_api_versions_from_entries(entries)["2026.2.0"],
        )
        fetch.assert_called_once_with(mirror.NVDA_API_VERSIONS_URL, timeout=30)

    def test_scheduled_refresh_falls_back_to_bundled_metadata(self):
        bundled = [self._entry((2026, 2, 0))]
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "nvdaAPIVersions.json")
            with open(path, "w", encoding="utf-8") as metadata_file:
                json.dump(bundled, metadata_file)
            with mock.patch.object(
                mirror,
                "http_get_json",
                side_effect=OSError("offline"),
            ):
                entries = mirror.load_nvda_api_version_entries(
                    path=path,
                    refresh=True,
                )
        self.assertEqual(bundled, entries)


class NvdaMasterParsingTests(unittest.TestCase):
    """Parse NVDA master the way it is actually written.

    Both declarations carry type annotations, so a pattern that treats the
    annotation's ":" as the assignment operator never matches and silently
    turns back_compat_to_version() into a constant. That is invisible in the
    build output and invisible to audit_catalog(), which reads the floor back
    from the build's own stats.json.
    """

    #: Deliberately not any real NVDA floor, and never FALLBACK_BACK_COMPAT_TO:
    #: a fixture that happens to match the fallback lets the broken pattern
    #: pass by falling back to the value the test was asserting.
    UNMISTAKABLE_FLOOR = (2031, 3, 0)

    @staticmethod
    def _apiSource(backCompatTo):
        """NVDA master's addonAPIVersion.py, verbatim in shape."""
        year, major, minor = backCompatTo
        return (
            "import buildVersion\n"
            "\n"
            "AddonApiVersionT = tuple[int, int, int]\n"
            "\n"
            "CURRENT: AddonApiVersionT = (\n"
            "\tbuildVersion.version_year,\n"
            "\tbuildVersion.version_major,\n"
            "\tbuildVersion.version_minor,\n"
            ")\n"
            "\n"
            f"BACK_COMPAT_TO: AddonApiVersionT = ({year}, {major}, {minor})\n"
            '"""\n'
            "As BACK_COMPAT_TO is incremented, the reasoning should be added below.\n"
            "(2027, 1, 0): Upgrade to python 3.14.\n"
            "(2026, 1, 0): Upgrade to python 3.13 and migration to 64bit from 32bit\n"
            '"""\n'
        )

    BUILD_VERSION_PY = (
        "def formatVersionForGUI():\n"
        '\treturn f"{version_year}.{version_major}.{version_minor}dev"\n'
        "\n"
        "version_year = 2027\n"
        "version_major = 1\n"
        "version_minor = 0\n"
        "version_build = 0\n"
    )

    def test_annotated_back_compat_to_is_read_from_master(self):
        self.assertNotEqual(
            mirror.FALLBACK_BACK_COMPAT_TO,
            self.UNMISTAKABLE_FLOOR,
            "fixture floor must differ from the fallback or this proves nothing",
        )
        source = self._apiSource(self.UNMISTAKABLE_FLOOR)
        with mock.patch.object(mirror, "http_get", return_value=source.encode()):
            self.assertEqual(self.UNMISTAKABLE_FLOOR, mirror.back_compat_to_version())

    def test_back_compat_to_ignores_the_changelog_tuples_below_it(self):
        # The docstring under the declaration lists older tuples; picking one of
        # those up would quietly lower every unlisted version's floor.
        source = self._apiSource(self.UNMISTAKABLE_FLOOR)
        self.assertIn("(2026, 1, 0)", source)
        with mock.patch.object(mirror, "http_get", return_value=source.encode()):
            self.assertEqual(self.UNMISTAKABLE_FLOOR, mirror.back_compat_to_version())

    def test_unreadable_master_falls_back_to_the_bundled_floor(self):
        with mock.patch.object(mirror, "http_get", side_effect=OSError("offline")):
            self.assertEqual(
                mirror.FALLBACK_BACK_COMPAT_TO, mirror.back_compat_to_version()
            )

    def test_bundled_fallback_matches_the_newest_known_release(self):
        # The fallback is only reached when NVDA master is unreachable, so
        # nothing else will catch it going stale. It must never sit below the
        # highest floor the bundled release metadata already knows about.
        floors = mirror.load_nvda_api_versions()
        self.assertEqual(max(floors.values()), mirror.FALLBACK_BACK_COMPAT_TO)

    def test_current_api_version_is_read_from_the_real_declarations(self):
        with mock.patch.object(
            mirror, "http_get", return_value=self.BUILD_VERSION_PY.encode()
        ):
            self.assertEqual("2027.1.0", mirror.current_nvda_api_version())

    def test_current_api_version_ignores_earlier_mentions(self):
        # formatVersionForGUI() names all three variables before they are
        # assigned; an unanchored search can match the wrong occurrence.
        source = "version_year = 1999\n" + self.BUILD_VERSION_PY
        with mock.patch.object(mirror, "http_get", return_value=source.encode()):
            self.assertEqual("1999.1.0", mirror.current_nvda_api_version())

    def test_dev_api_version_uses_master_floor_when_datastore_omits_it(self):
        # The failure this whole class exists for: the datastore has not listed
        # the in-development release yet, so its floor comes from master. A
        # wrong floor here publishes add-ons that release will refuse to load.
        floors = mirror.nvda_api_versions_from_entries(
            [NvdaReleaseMetadataTests._entry((2026, 2, 0))]
        )
        source = self._apiSource(self.UNMISTAKABLE_FLOOR)
        with mock.patch.object(mirror, "http_get", return_value=source.encode()):
            master = mirror.back_compat_to_version()
        self.assertEqual(self.UNMISTAKABLE_FLOOR, floors.get("2031.3.0", master))


class PinnedForkPolicyTests(unittest.TestCase):
    def test_explicitly_included_variant_does_not_compare_parent_version(self):
        with mock.patch.object(
            mirror,
            "_github_fork_release_qualifies",
            side_effect=AssertionError("parent comparison should be bypassed"),
        ):
            self.assertTrue(
                mirror._pinned_fork_release_qualifies(
                    {"fork_policy": "include"},
                    "example/variant",
                    (1, 0, 0),
                )
            )

    def test_default_policy_requires_newer_fork(self):
        with mock.patch.object(
            mirror,
            "_github_fork_release_qualifies",
            return_value=False,
        ) as qualifies:
            self.assertFalse(
                mirror._pinned_fork_release_qualifies(
                    {}, "example/fork", (1, 0, 0)
                )
            )
        qualifies.assert_called_once_with("example/fork", (1, 0, 0))

    def test_unknown_policy_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "invalid pinned fork_policy"):
            mirror._pinned_fork_release_qualifies(
                {"fork_policy": "sometimes"},
                "example/fork",
                (1, 0, 0),
            )


class DedupeTests(unittest.TestCase):
    def test_nvdajp_stable_replaces_older_date_numbered_copies(self):
        for name, old_version in (("kgsbraille", "241111"), ("nvdajp_jtalk", "210216n")):
            with self.subTest(addon=name):
                old = {
                    "name": name, "channel": "stable", "source": "ru",
                    "version": old_version, "download_url": "https://nvda.ru/old.nvda-addon",
                }
                upstream = dict(
                    old, source="github_owner", version="2026.3.1jp",
                    source_url="https://github.com/nvdajp/nvdajp",
                    download_url="https://github.com/nvdajp/nvdajp/releases/download/current/addon.nvda-addon",
                )
                beta = dict(upstream, channel="beta", version="261128m")
                self.assertEqual([upstream, beta], mirror.dedupe([old, upstream, beta]))
                self.assertEqual([old, beta], mirror.dedupe([old, beta]))

    def test_pinned_release_wins_over_stale_bestmidi_metadata(self):
        shared = {
            "name": "pantheraspeech",
            "channel": "stable",
            "download_url": "https://example.invalid/panthera.nvda-addon",
            "summary": "Panthera Speech",
            "description": "",
        }
        bestmidi = dict(shared, source="bestmidi", version="1.5.0")
        pinned = dict(shared, source="pinned", version="2.0.1")

        self.assertEqual("2.0.1", mirror.dedupe([bestmidi, pinned])[0]["version"])

    def test_64_bit_build_beats_its_32_bit_sibling(self):
        base = "https://github.com/dectalk/SharpVoxTTS/releases/download/latest/SharpVoxTTS-"
        rows = [
            {"name": "SharpVox TTS", "channel": "stable", "source": "github_owner",
             "version": "0.1.0", "download_url": f"{base}{bits}bit-ea2edc8.nvda-addon"}
            for bits in (32, 64)
        ]
        for order in (rows, rows[::-1]):
            [winner] = mirror.dedupe(order)
            self.assertIn("64bit", winner["download_url"])

    def test_addon_ids_are_deduplicated_case_insensitively(self):
        shared = {
            "channel": "stable",
            "download_url": "https://example.invalid/addon.nvda-addon",
            "summary": "Example",
            "description": "",
        }
        official = dict(shared, name="ExampleAddon", source="official")
        community = dict(shared, name="exampleaddon", source="bestmidi")

        result = mirror.dedupe([community, official])
        self.assertEqual(1, len(result))
        self.assertEqual("ExampleAddon", result[0]["name"])

    def test_dedupe_losers_are_recorded_not_silently_dropped(self):
        shared = {
            "name": "exampleAddon",
            "channel": "stable",
            "download_url": "https://example.invalid/example.nvda-addon",
            "summary": "Example",
            "description": "",
        }
        bestmidi = dict(shared, source="bestmidi", version="1.0")
        author = dict(shared, source="github_owner", version="1.1")
        dev = dict(shared, channel="dev", source="bestmidi", version="1.0")

        kept = mirror.dedupe([bestmidi, author, dev])
        rejected = mirror.dedupe_rejections([bestmidi, author, dev], kept)

        self.assertEqual(2, len(kept))
        self.assertEqual(1, len(rejected))
        self.assertEqual("exampleAddon", rejected[0]["addonId"])
        self.assertEqual("bestmidi", rejected[0]["source"])
        self.assertIn("github_owner", rejected[0]["reason"])
        self.assertIn("1.1", rejected[0]["reason"])

    def test_es_alias_drops_are_recorded_not_silently_dropped(self):
        official = {
            "name": "exampleAddon", "channel": "stable", "source": "official",
            "download_url": "https://example.invalid/a.nvda-addon",
            "summary": "Example", "description": "", "version": "1.0",
        }
        alias = dict(official, source="es", name="Example Addon")
        original = dict(official, source="es", name="spanishOnlyAddon")

        kept = mirror.keep_original_es_entries([official, alias, original])
        rejected = mirror.es_alias_rejections(
            [official, alias, original], kept)

        self.assertEqual(2, len(kept))
        self.assertEqual(1, len(rejected))
        self.assertEqual("Example Addon", rejected[0]["addonId"])
        self.assertEqual("es", rejected[0]["source"])
        self.assertIn("stronger source", rejected[0]["reason"])

    def test_dedupe_drops_author_builds_older_than_newest_stable(self):
        base = {
            "name": "wintenApps", "source": "github_owner",
            "source_url": "https://github.com/josephsl/wintenApps",
            "summary": "Windows App Essentials", "description": "",
        }
        new = dict(base, version="26.12", channel="stable",
                   submission_ms=1793000000000, download_url="https://a/26.12")
        dated_dev = dict(base, version="20220922A-dev", channel="dev",
                         submission_ms=1661706352000, download_url="https://a/dev")
        try_build = dict(base, version="try-114145-20220914", channel="stable",
                         submission_ms=1661706352000, download_url="https://a/try")
        store_beta = dict(base, source="official", version="26.04.2026",
                          channel="beta", submission_ms=1, download_url="https://a/b")

        kept = mirror.dedupe([dated_dev, try_build, new, store_beta])

        self.assertEqual(
            {("stable", "26.12"), ("beta", "26.04.2026")},
            {(e["channel"], e["version"]) for e in kept},
        )

    def test_release_candidate_takes_highest_build_in_one_release(self):
        names = ["wintenApps-26.11.1.nvda-addon", "wintenApps-26.11.nvda-addon",
                 "wintenApps-26.12.nvda-addon"]
        releases = [{"tag_name": "26.11", "assets": [
            {"name": n, "browser_download_url": f"https://dl/{n}"} for n in names]}]
        (candidate,) = mirror._release_asset_candidates_from_records(
            "josephsl/wintenApps", releases)
        self.assertEqual("wintenApps-26.12.nvda-addon", candidate["asset_name"])

    def test_dedupe_rejections_empty_when_nothing_lost(self):
        entry = {
            "name": "exampleAddon",
            "channel": "stable",
            "download_url": "https://example.invalid/example.nvda-addon",
            "summary": "Example",
            "description": "",
            "source": "bestmidi",
            "version": "1.0",
        }
        self.assertEqual([], mirror.dedupe_rejections([entry], [entry]))

    def test_direct_author_release_wins_over_store_copy(self):
        shared = {
            "name": "exampleAddon",
            "channel": "stable",
            "download_url": "https://example.invalid/example.nvda-addon",
            "summary": "Example",
            "description": "",
        }
        official = dict(shared, source="official", version="1.0")
        author = dict(shared, source="github_owner", version="1.1")

        self.assertEqual("1.1", mirror.dedupe([official, author])[0]["version"])

    def test_official_scan_results_kept_when_identical_file_wins_via_author(self):
        shared = {
            "name": "exampleAddon",
            "channel": "stable",
            "download_url": "https://example.invalid/example.nvda-addon",
            "summary": "Example",
            "description": "",
            "sha256": "a" * 64,
        }
        scan = {
            "virusTotal": [
                {"last_analysis_stats": {"malicious": 0, "undetected": 64}}
            ],
            "vtScanUrl": "https://www.virustotal.com/gui/file/example",
        }
        official = dict(shared, source="official", version="1.0", scan_results=scan)
        author = dict(shared, source="github_owner", version="1.1")

        winner = mirror.dedupe([official, author])[0]
        self.assertEqual("github_owner", winner["source"])
        self.assertEqual(scan, winner["scan_results"])

    def test_scan_results_not_carried_across_different_files(self):
        shared = {
            "name": "exampleAddon",
            "channel": "stable",
            "download_url": "https://example.invalid/example.nvda-addon",
            "summary": "Example",
            "description": "",
        }
        scan = {
            "virusTotal": [{"last_analysis_stats": {}}],
            "vtScanUrl": "https://www.virustotal.com/gui/file/1",
        }
        official = dict(
            shared,
            source="official",
            version="1.0",
            sha256="a" * 64,
            scan_results=scan,
        )
        author = dict(shared, source="github_owner", version="1.1", sha256="b" * 64)

        winner = mirror.dedupe([official, author])[0]
        self.assertNotIn("scan_results", winner)

    def test_official_winner_keeps_its_own_scan_results(self):
        shared = {
            "name": "exampleAddon",
            "channel": "stable",
            "download_url": "https://example.invalid/example.nvda-addon",
            "summary": "Example",
            "description": "",
            "sha256": "a" * 64,
        }
        scan = {
            "virusTotal": [{"last_analysis_stats": {}}],
            "vtScanUrl": "https://www.virustotal.com/gui/file/1",
        }
        official = dict(shared, source="official", version="2.0", scan_results=scan)
        community = dict(shared, source="ru", version="1.0")

        winner = mirror.dedupe([community, official])[0]
        self.assertEqual("official", winner["source"])
        self.assertEqual(scan, winner["scan_results"])


class TransformTests(unittest.TestCase):
    def test_store_source_is_exposed_with_a_human_readable_name(self):
        entry = {
            "name": "exampleAddon",
            "summary": "Example",
            "description": "An example add-on.",
            "author": "Example Author",
            "version": "1.0",
            "channel": "stable",
            "download_url": "https://example.invalid/example.nvda-addon",
            "source": "ru",
        }

        result = mirror.transform(entry, "a" * 64)

        self.assertEqual("NVDA Add-ons RU", result["storeSource"])

    def test_every_configured_source_has_a_display_name(self):
        self.assertEqual(
            {"official", "pinned", "github_owner", "forgejo_owner",
             "ru", "bestmidi", "es"},
            set(mirror.STORE_SOURCE_LABELS),
        )


class SpanishCatalogTests(unittest.TestCase):
    def test_aliases_are_not_mistaken_for_original_addons(self):
        official = {"name": "ifInterpreters", "source": "official"}
        alias = {
            "name": "IF Interpreters",
            "catalog_name": "IF Interpreters",
            "catalog_file": "ifinterpreters",
            "source": "es",
        }
        original = {
            "name": "newSpanishAddon",
            "catalog_name": "newSpanishAddon",
            "catalog_file": "newspanishaddon",
            "source": "es",
        }

        result = mirror.keep_original_es_entries([official, alias, original])
        self.assertEqual([official, original], result)

    def test_known_product_name_maps_to_internal_id(self):
        community = {"name": "codefactory-py3", "source": "ru"}
        spanish = {
            "name": "codefactory",
            "catalog_name": "codefactory",
            "catalog_file": "codefactory",
            "source": "es",
        }

        self.assertEqual(
            [community],
            mirror.keep_original_es_entries([community, spanish]),
        )

    def test_dev_entry_does_not_hide_stable_spanish_release(self):
        russian_dev = {
            "name": "exampleAddon",
            "channel": "dev",
            "source": "ru",
        }
        spanish_stable = {
            "name": "exampleAddon",
            "catalog_name": "exampleAddon",
            "catalog_file": "exampleAddon",
            "channel": "stable",
            "source": "es",
        }

        self.assertEqual(
            [russian_dev, spanish_stable],
            mirror.keep_original_es_entries([russian_dev, spanish_stable]),
        )


class GitHubOwnerTests(unittest.TestCase):
    def test_release_tag_version_rejects_incidental_digits(self):
        self.assertIsNone(mirror._release_tag_version("sound_lib1"))
        self.assertEqual((0, 2, 1), mirror._release_tag_version("v0.2.1"))
        self.assertEqual((301, 0, 0), mirror._release_tag_version("v-301"))

    def test_owner_repository_discovery_tracks_fork_parents(self):
        response = {
            "owner0": {
                "repositories": {
                    "nodes": [
                        {"nameWithOwner": "example/original", "isFork": False},
                        {
                            "nameWithOwner": "example/forked",
                            "isFork": True,
                            "parent": {"nameWithOwner": "upstream/original"},
                        },
                    ],
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                }
            }
        }
        with mock.patch.object(mirror, "_github_graphql", return_value=response):
            repositories, fork_parents = mirror._github_owner_repository_names(
                [{"login": "example"}]
            )

        self.assertEqual({"example/original", "example/forked"}, repositories)
        self.assertEqual(
            {"example/forked": "upstream/original"},
            fork_parents,
        )

    def test_owner_repository_exclusion_overrides_newer_fork_policy(self):
        response = {
            "owner0": {
                "repositories": {
                    "nodes": [
                        {
                            "nameWithOwner": "example/tdesktopnvda",
                            "isFork": True,
                            "parent": {"nameWithOwner": "upstream/tdesktopnvda"},
                        },
                        {"nameWithOwner": "example/original", "isFork": False},
                    ],
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                }
            }
        }
        with mock.patch.object(mirror, "_github_graphql", return_value=response):
            repositories, fork_parents = mirror._github_owner_repository_names(
                [{"login": "example", "exclude_repositories": ["tdesktopnvda"]}]
            )

        self.assertEqual({"example/original"}, repositories)
        self.assertEqual({}, fork_parents)

    def test_deleted_owner_account_is_skipped(self):
        response = {
            "owner0": None,
            "owner1": {
                "repositories": {
                    "nodes": [{"nameWithOwner": "present/addon", "isFork": False}],
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                }
            },
        }
        with mock.patch.object(mirror, "_github_graphql", return_value=response):
            repositories, fork_parents = mirror._github_owner_repository_names(
                [{"login": "deleted"}, {"login": "present"}]
            )

        self.assertEqual({"present/addon"}, repositories)
        self.assertEqual({}, fork_parents)

    def test_oversized_batch_is_split_until_it_fits(self):
        def graphql(query):
            if query.count("repositoryOwner(") > 1:
                raise RuntimeError("GitHub GraphQL errors: [{'type': 'RESOURCE_LIMITS_EXCEEDED'}]")
            login = re.search(r'login:"([^"]+)"', query).group(1)
            return {"owner0": {"repositories": {
                "nodes": [{"nameWithOwner": f"{login}/addon", "isFork": False}],
                "pageInfo": {"hasNextPage": False, "endCursor": None},
            }}}

        with mock.patch.object(mirror, "_github_graphql", side_effect=graphql):
            repositories, _ = mirror._github_owner_repository_names(
                [{"login": "a"}, {"login": "b"}, {"login": "c"}]
            )
        self.assertEqual({"a/addon", "b/addon", "c/addon"}, repositories)

    def test_every_owner_missing_stops_publication(self):
        with mock.patch.object(
            mirror, "_github_graphql", return_value={"owner0": None}
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "no configured GitHub account resolved",
            ):
                mirror._github_owner_repository_names([{"login": "deleted"}])

    def test_deleted_repository_is_dropped_instead_of_failing_the_build(self):
        cache = {
            "__discovery__": {
                "addon_repositories": ["example/gone", "example/live"],
                "scanned_repositories": ["example/gone", "example/live"],
                "release_state": {"example/gone": {}, "example/live": {}},
            }
        }
        state = ([], {"etag": None, "candidates": [], "latest_version": None})

        def release_state(repo, previous_state=None):
            if repo == "example/gone":
                raise httpError(
                    "https://api.github.invalid", 404, "Not Found"
                )
            return state

        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "githubOwners.json")
            cache_path = os.path.join(directory, "githubOwnerCache.json")
            with open(config_path, "w", encoding="utf-8") as config_file:
                json.dump({"logins": ["example"]}, config_file)
            with open(cache_path, "w", encoding="utf-8") as cache_file:
                json.dump(cache, cache_file)

            with mock.patch.object(mirror, "GITHUB_TOKEN", ""),                 mock.patch.object(
                    mirror,
                    "_github_owner_repositories",
                    return_value=(["example/live"], {}),
                ),                 mock.patch.object(
                    mirror, "_github_release_asset_state", side_effect=release_state
                ):
                entries = mirror.fetch_github_owners(config_path, cache_path)

            with open(cache_path, "r", encoding="utf-8") as cache_file:
                written = json.load(cache_file)

        self.assertEqual([], entries)
        discovery = written["__discovery__"]
        self.assertEqual(["example/live"], discovery["addon_repositories"])
        self.assertEqual(["example/live"], discovery["scanned_repositories"])
        self.assertNotIn("example/gone", discovery["release_state"])

    def test_missing_configured_repository_still_stops_publication(self):
        cache = {
            "__discovery__": {
                "addon_repositories": ["example/gone"],
                "scanned_repositories": ["example/gone"],
            }
        }

        def release_state(repo, previous_state=None):
            raise httpError(
                "https://api.github.invalid", 404, "Not Found"
            )

        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "githubOwners.json")
            cache_path = os.path.join(directory, "githubOwnerCache.json")
            with open(config_path, "w", encoding="utf-8") as config_file:
                json.dump(
                    {"owners": [{"login": "example", "repositories": ["gone"]}]},
                    config_file,
                )
            with open(cache_path, "w", encoding="utf-8") as cache_file:
                json.dump(cache, cache_file)

            with mock.patch.object(mirror, "GITHUB_TOKEN", ""),                 mock.patch.object(
                    mirror,
                    "_github_owner_repositories",
                    return_value=(["example/gone"], {}),
                ),                 mock.patch.object(
                    mirror, "_github_release_asset_state", side_effect=release_state
                ):
                with self.assertRaisesRegex(
                    RuntimeError,
                    "refusing to publish incomplete GitHub author discovery",
                ):
                    mirror.fetch_github_owners(config_path, cache_path)

    def test_first_time_repository_checks_are_rationed_across_runs(self):
        self._check_first_time_ration(
            "", mock.patch.object(mirror, "GITHUB_NEW_REPOSITORY_BUDGET", 2)
        )

    def test_token_uses_the_authenticated_first_time_budget(self):
        self._check_first_time_ration(
            "t", mock.patch.object(mirror, "_github_first_time_budget", return_value=2)
        )

    def test_first_time_budget_keeps_the_quota_reserve(self):
        def budget(remaining):
            answer = {"resources": {"core": {"remaining": remaining}}}
            with mock.patch.object(mirror, "GITHUB_TOKEN", "t"),                     mock.patch.object(mirror, "http_get_json", return_value=answer):
                return mirror._github_first_time_budget()

        cap = mirror.GITHUB_NEW_REPOSITORY_BUDGET_AUTHENTICATED
        reserve = mirror.GITHUB_QUOTA_RESERVE
        self.assertEqual(cap, budget(reserve + 2 * cap + 500))
        self.assertEqual(50, budget(reserve + 100))
        self.assertEqual(0, budget(reserve - 1))
        with mock.patch.object(mirror, "GITHUB_TOKEN", "t"),                 mock.patch.object(mirror, "http_get_json", side_effect=OSError):
            self.assertEqual(
                mirror.GITHUB_NEW_REPOSITORY_BUDGET, mirror._github_first_time_budget()
            )
        with mock.patch.object(mirror, "GITHUB_TOKEN", ""):
            self.assertEqual(
                mirror.GITHUB_NEW_REPOSITORY_BUDGET, mirror._github_first_time_budget()
            )

    def _check_first_time_ration(self, token, budget_patch):
        cache = {
            "__discovery__": {
                "addon_repositories": [],
                "scanned_repositories": ["example/a", "example/b", "example/c"],
                "pending_repositories": ["example/a", "example/b", "example/c"],
            }
        }
        checked = []

        def release_state(repo, previous_state=None):
            checked.append(repo)
            return [], {"etag": None, "candidates": [], "latest_version": None}

        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "githubOwners.json")
            cache_path = os.path.join(directory, "githubOwnerCache.json")
            with open(config_path, "w", encoding="utf-8") as config_file:
                json.dump({"logins": ["example"]}, config_file)
            with open(cache_path, "w", encoding="utf-8") as cache_file:
                json.dump(cache, cache_file)

            with mock.patch.object(mirror, "GITHUB_TOKEN", token),                 budget_patch,                 mock.patch.object(
                    mirror, "_github_owner_repositories", return_value=([], {})
                ),                 mock.patch.object(
                    mirror, "_github_owner_repository_names",
                    return_value=({"example/a", "example/b", "example/c"}, {}),
                ),                 mock.patch.object(
                    mirror, "_github_search_repository_stamps", return_value={}
                ),                 mock.patch.object(
                    mirror, "_github_release_asset_state", side_effect=release_state
                ):
                mirror.fetch_github_owners(config_path, cache_path)

            with open(cache_path, "r", encoding="utf-8") as cache_file:
                written = json.load(cache_file)

        self.assertEqual(["example/a", "example/b"], sorted(checked))
        self.assertEqual(
            ["example/c"], written["__discovery__"]["pending_repositories"]
        )

    def test_search_discovery_updates_queue_only_new_or_changed(self):
        stamps = {
            "Example/Known": "2026-10-16T00:00:00Z",
            "example/fresh": "2026-10-16T01:00:00Z",
            "example/quiet": "2026-10-15T01:00:00Z",
            "example/changed": "2026-10-16T02:00:00Z",
        }
        seen = {
            "example/known": "2026-10-16T00:00:00Z",
            "example/quiet": "2026-10-15T01:00:00Z",
            "example/changed": "2026-10-15T02:00:00Z",
        }
        queued, new_seen = mirror._search_discovery_updates(
            stamps, {"example/known"}, seen
        )
        self.assertEqual({"example/fresh", "example/changed"}, queued)
        self.assertEqual(
            {
                "example/fresh": "2026-10-16T01:00:00Z",
                "example/quiet": "2026-10-15T01:00:00Z",
                "example/changed": "2026-10-16T02:00:00Z",
            },
            new_seen,
        )

    def test_search_discovery_queues_new_repositories(self):
        cache = {
            "__discovery__": {
                "addon_repositories": [],
                "scanned_repositories": [],
                "pending_repositories": [],
            }
        }
        checked = []

        def release_state(repo, previous_state=None):
            checked.append(repo)
            return [], {"etag": None, "candidates": [], "latest_version": None}

        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "githubOwners.json")
            cache_path = os.path.join(directory, "githubOwnerCache.json")
            with open(config_path, "w", encoding="utf-8") as config_file:
                json.dump({"logins": ["example"]}, config_file)
            with open(cache_path, "w", encoding="utf-8") as cache_file:
                json.dump(cache, cache_file)

            with (
                mock.patch.object(mirror, "GITHUB_TOKEN", "token"),
                mock.patch.object(
                    mirror,
                    "_github_owner_repository_names",
                    return_value=(set(), {}),
                ),
                mock.patch.object(
                    mirror,
                    "_github_search_repository_stamps",
                    return_value={"example/found": "2026-10-16T00:00:00Z"},
                ),
                mock.patch.object(mirror, "_github_first_time_budget", return_value=1),
                mock.patch.object(
                    mirror, "_github_release_asset_state", side_effect=release_state
                ),
            ):
                mirror.fetch_github_owners(config_path, cache_path)

            with open(cache_path, "r", encoding="utf-8") as cache_file:
                written = json.load(cache_file)

        self.assertEqual(["example/found"], checked)
        discovery = written["__discovery__"]
        self.assertEqual(
            {"example/found": "2026-10-16T00:00:00Z"}, discovery["search_seen"]
        )
        self.assertGreater(discovery["last_search_scan"], 0)

    def test_search_discovery_failure_keeps_previous_state(self):
        cache = {
            "__discovery__": {
                "addon_repositories": [],
                "scanned_repositories": [],
                "pending_repositories": [],
                "last_search_scan": 0,
                "search_repositories": [],
                "search_seen": {"example/old": "2026-10-01T00:00:00Z"},
            }
        }

        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "githubOwners.json")
            cache_path = os.path.join(directory, "githubOwnerCache.json")
            with open(config_path, "w", encoding="utf-8") as config_file:
                json.dump({"logins": ["example"]}, config_file)
            with open(cache_path, "w", encoding="utf-8") as cache_file:
                json.dump(cache, cache_file)

            with (
                mock.patch.object(mirror, "GITHUB_TOKEN", "token"),
                mock.patch.object(
                    mirror,
                    "_github_owner_repository_names",
                    return_value=(set(), {}),
                ),
                mock.patch.object(
                    mirror,
                    "_github_search_repository_stamps",
                    side_effect=RuntimeError("search unavailable"),
                ),
            ):
                mirror.fetch_github_owners(config_path, cache_path)

            with open(cache_path, "r", encoding="utf-8") as cache_file:
                written = json.load(cache_file)

        discovery = written["__discovery__"]
        self.assertEqual(
            {"example/old": "2026-10-01T00:00:00Z"}, discovery["search_seen"]
        )
        self.assertEqual(0, discovery["last_search_scan"])

    def test_rate_limited_first_time_check_waits_for_the_next_run(self):
        cache = {
            "__discovery__": {
                "addon_repositories": [],
                "scanned_repositories": ["example/new"],
                "pending_repositories": ["example/new"],
            }
        }

        def release_state(repo, previous_state=None):
            raise httpError(
                "https://api.github.invalid", 403, "rate limit"
            )

        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "githubOwners.json")
            cache_path = os.path.join(directory, "githubOwnerCache.json")
            with open(config_path, "w", encoding="utf-8") as config_file:
                json.dump({"logins": ["example"]}, config_file)
            with open(cache_path, "w", encoding="utf-8") as cache_file:
                json.dump(cache, cache_file)

            with mock.patch.object(mirror, "GITHUB_TOKEN", ""),                 mock.patch.object(
                    mirror, "_github_owner_repositories", return_value=([], {})
                ),                 mock.patch.object(
                    mirror, "_github_release_asset_state", side_effect=release_state
                ):
                mirror.fetch_github_owners(config_path, cache_path)

            with open(cache_path, "r", encoding="utf-8") as cache_file:
                written = json.load(cache_file)

        self.assertEqual(
            ["example/new"], written["__discovery__"]["pending_repositories"]
        )

    def test_spent_quota_is_not_retried_but_secondary_limit_is(self):
        from email.message import Message

        def refuse(remaining):
            headers = Message()
            headers["X-RateLimit-Remaining"] = remaining
            error = HTTPError("https://api.github.invalid", 403, "x", headers, None)
            self.addCleanup(error.close)
            return error

        for remaining, calls in (("0", 1), ("12", 4)):
            with mock.patch.object(mirror, "http_get_json",
                                   side_effect=[refuse(remaining)] * 4) as get, \
                    mock.patch.object(mirror.time, "sleep"):
                with self.assertRaises(HTTPError):
                    mirror._github_json("https://api.github.invalid/x")
            self.assertEqual(calls, get.call_count)

    def test_rate_limited_owner_listing_checks_cached_repositories(self):
        cache = {
            "__discovery__": {
                "addon_repositories": ["example/published"],
                "scanned_repositories": ["example/published"],
            }
        }
        checked = []

        def release_state(repo, previous_state=None):
            checked.append(repo)
            return [], {}

        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "githubOwners.json")
            cache_path = os.path.join(directory, "githubOwnerCache.json")
            with open(config_path, "w", encoding="utf-8") as config_file:
                json.dump({"owners": [{"login": "example",
                                       "repositories": ["published"]}]},
                          config_file)
            with open(cache_path, "w", encoding="utf-8") as cache_file:
                json.dump(cache, cache_file)
            for code in (403, 404):
                checked.clear()
                with mock.patch.object(mirror, "GITHUB_TOKEN", ""), \
                        mock.patch.object(
                            mirror, "_github_owner_repositories",
                            side_effect=httpError(
                                "https://api.github.invalid", code, "x")
                        ), mock.patch.object(
                            mirror, "_github_release_asset_state",
                            side_effect=release_state):
                    if code == 404:
                        with self.assertRaises(HTTPError):
                            mirror.fetch_github_owners(config_path, cache_path)
                    else:
                        mirror.fetch_github_owners(config_path, cache_path)
                        self.assertEqual(["example/published"], checked)

    def test_rate_limited_unverified_repository_is_skipped_not_fatal(self):
        cache = {
            "__discovery__": {
                "addon_repositories": ["example/published"],
                "scanned_repositories": ["example/published"],
                "release_state": {"example/published": {"etag": '"e"'}},
            }
        }

        def release_state(repo, previous_state=None):
            raise httpError(
                "https://api.github.invalid", 403, "rate limit"
            )

        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "githubOwners.json")
            cache_path = os.path.join(directory, "githubOwnerCache.json")
            with open(config_path, "w", encoding="utf-8") as config_file:
                json.dump({"logins": ["example"]}, config_file)
            with open(cache_path, "w", encoding="utf-8") as cache_file:
                json.dump(cache, cache_file)

            with mock.patch.object(mirror, "GITHUB_TOKEN", ""),                 mock.patch.object(
                    mirror, "_github_owner_repositories", return_value=([], {})
                ),                 mock.patch.object(
                    mirror, "_github_release_asset_state", side_effect=release_state
                ):
                # GitHub quota never holds back the rest of the catalog.
                entries = mirror.fetch_github_owners(config_path, cache_path)

            with open(cache_path, "r", encoding="utf-8") as cache_file:
                written = json.load(cache_file)

        self.assertEqual([], entries)
        # The unverified state is kept for the next run's retry.
        self.assertEqual(
            {"etag": '"e"'},
            written["__discovery__"]["release_state"]["example/published"],
        )

    def test_failed_discovery_saves_verified_release_states(self):
        cache = {
            "__discovery__": {
                "addon_repositories": ["example/ok", "example/blocked"],
                "scanned_repositories": ["example/ok", "example/blocked"],
                "release_state": {},
            },
            "old-entry": {"source": "github_owner"},
            "__forgejo__": {"release_state": {}, "entries": {}},
        }

        def release_state(repo, previous_state=None):
            if repo == "example/ok":
                return [], {
                    "etag": '"ok"',
                    "candidates": [],
                    "latest_version": "1.0",
                }
            # A real refusal, not an outage: only those still stop the source.
            raise httpError(
                "https://api.github.invalid", 401, "bad credentials"
            )

        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "githubOwners.json")
            cache_path = os.path.join(directory, "githubOwnerCache.json")
            with open(config_path, "w", encoding="utf-8") as config_file:
                json.dump(
                    {"owners": [{
                        "login": "example",
                        "repositories": ["ok", "blocked"],
                    }]},
                    config_file,
                )
            with open(cache_path, "w", encoding="utf-8") as cache_file:
                json.dump(cache, cache_file)

            with mock.patch.object(mirror, "GITHUB_TOKEN", ""),                 mock.patch.object(
                    mirror,
                    "_github_owner_repositories",
                    return_value=(["example/ok", "example/blocked"], {}),
                ),                 mock.patch.object(
                    mirror, "_github_release_asset_state", side_effect=release_state
                ):
                with self.assertRaisesRegex(
                    RuntimeError,
                    "refusing to publish incomplete GitHub author discovery",
                ):
                    mirror.fetch_github_owners(config_path, cache_path)

            with open(cache_path, "r", encoding="utf-8") as cache_file:
                written = json.load(cache_file)

        # The verified state persists so the next run retries only the rest;
        # old entries and the Forgejo section ride along untouched.
        self.assertEqual(
            '"ok"',
            written["__discovery__"]["release_state"]["example/ok"]["etag"],
        )
        self.assertNotIn(
            "example/blocked",
            written["__discovery__"]["release_state"],
        )
        self.assertEqual({"source": "github_owner"}, written["old-entry"])
        self.assertIn("__forgejo__", written)

    def test_a_bare_socket_error_is_an_outage_not_a_rejection(self):
        # macOS raised this mid-discovery and blocked every GitHub author.
        self.assertTrue(mirror._github_outage(
            OSError(49, "Can't assign requested address")))

    def test_rate_limited_repository_reuses_verified_release_state(self):
        cached_candidates = [{
            "repo": "example/published",
            "channel": "stable",
            "asset_name": "demo-1.0.nvda-addon",
            "download_url": "https://example.invalid/demo-1.0.nvda-addon",
            "cache_key": "k1",
            "release_tag": "1.0",
            "published_at": "2026-09-01T00:00:00Z",
            "changelog": "",
        }]
        cache = {
            "__discovery__": {
                "addon_repositories": ["example/published"],
                "scanned_repositories": ["example/published"],
                "release_state": {
                    "example/published": {
                        "etag": '"e"',
                        "candidates": cached_candidates,
                        "latest_version": [1, 0, 0],
                    },
                },
            },
            # Derived, not hardcoded: the key carries a schema version that is
            # applied at lookup, so a bump must not silently break this test
            # into passing against a key nothing will ever look up.
            mirror._owner_cache_key(cached_candidates[0]): {
                "addonId": "demo",
                "displayName": "Demo",
                "download_url": cached_candidates[0]["download_url"],
                "sha256": "a" * 64,
                "size": 123,
            },
        }

        def release_state(repo, previous_state=None):
            raise httpError("https://api.github.invalid", 403, "rate limit")

        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "githubOwners.json")
            cache_path = os.path.join(directory, "githubOwnerCache.json")
            with open(config_path, "w", encoding="utf-8") as config_file:
                json.dump({"logins": ["example"]}, config_file)
            with open(cache_path, "w", encoding="utf-8") as cache_file:
                json.dump(cache, cache_file)

            with mock.patch.object(mirror, "GITHUB_TOKEN", ""),                 mock.patch.object(
                    mirror, "_github_owner_repositories", return_value=([], {})
                ),                 mock.patch.object(
                    mirror, "_github_release_asset_state", side_effect=release_state
                ):
                entries = mirror.fetch_github_owners(config_path, cache_path)

            with open(cache_path, "r", encoding="utf-8") as cache_file:
                written = json.load(cache_file)

        self.assertEqual(1, len(entries))
        self.assertEqual(
            cached_candidates[0]["download_url"], entries[0]["download_url"]
        )
        self.assertEqual(
            '"e"',
            written["__discovery__"]["release_state"]["example/published"]["etag"],
        )

    def test_rate_limited_artifact_repository_reuses_verified_file_list(self):
        candidate = {
            "repo": "example/artifacts",
            "channel": "stable",
            "asset_name": "demo-1.0.nvda-addon",
            "download_url": "https://example.invalid/raw/demo-1.0.nvda-addon",
            "cache_key": "https://example.invalid/raw/demo-1.0.nvda-addon#s",
            "release_tag": "",
            "published_at": None,
            "changelog": "",
        }
        entry = {
            "addonId": "demo",
            "displayName": "Demo",
            "download_url": candidate["download_url"],
            "sha256": "a" * 64,
            "size": 123,
        }
        config = {"owners": [{
            "login": "example",
            "repositories": [],
            "artifact_repositories": [
                {"repo": "example/artifacts", "ref": "master"},
            ],
        }]}

        def run(cache, artifact_result):
            with tempfile.TemporaryDirectory() as directory:
                config_path = os.path.join(directory, "githubOwners.json")
                cache_path = os.path.join(directory, "githubOwnerCache.json")
                with open(config_path, "w", encoding="utf-8") as config_file:
                    json.dump(config, config_file)
                with open(cache_path, "w", encoding="utf-8") as cache_file:
                    json.dump(cache, cache_file)
                with mock.patch.object(mirror, "GITHUB_TOKEN", ""), \
                        mock.patch.object(
                            mirror, "_github_owner_repositories",
                            return_value=([], {}),
                        ), \
                        mock.patch.object(
                            mirror, "_github_artifact_candidates",
                            side_effect=artifact_result,
                        ), \
                        mock.patch.object(
                            mirror, "_github_release_asset_state",
                            return_value=([], {"candidates": []}),
                        ):
                    entries = mirror.fetch_github_owners(config_path, cache_path)
                with open(cache_path, "r", encoding="utf-8") as cache_file:
                    return entries, json.load(cache_file)

        cache_key = mirror._owner_cache_key(candidate)
        # A verified run records the file list.
        entries, written = run({cache_key: entry}, lambda spec: [candidate])
        self.assertEqual(1, len(entries))
        self.assertEqual(
            [candidate],
            written["__discovery__"]["artifact_state"]["example/artifacts"],
        )

        def spent(spec):
            raise httpError("https://api.github.invalid", 403, "rate limit")

        # A spent quota publishes that list instead of failing the source.
        entries, written = run(written, spent)
        self.assertEqual(
            [candidate["download_url"]], [e["download_url"] for e in entries]
        )
        self.assertEqual(
            [candidate],
            written["__discovery__"]["artifact_state"]["example/artifacts"],
        )

        # Never verified: skipped for this build, never fatal.
        entries, written = run({}, spent)
        self.assertEqual([], entries)
        self.assertNotIn(
            "example/artifacts", written["__discovery__"]["artifact_state"]
        )

    def test_telegram_configuration_selects_original_owner(self):
        owners = mirror._load_github_owners()
        by_login = {spec["login"].casefold(): spec for spec in owners}

        self.assertIn("keyang556", by_login)
        # The owner's own account publishes on Forgejo now; its GitHub
        # entry is gone, so its contribution forks there can no longer
        # shadow the originals.
        self.assertNotIn("serrebidev", by_login)
        forgejo = mirror._load_forgejo_owners()
        by_forgejo = {spec["login"].casefold(): spec for spec in forgejo}
        self.assertIn(
            "AppleMusicNVDA",
            by_forgejo["serrebi"]["repositories"],
        )

    def test_requested_authors_stay_configured(self):
        # Requested by name. accessolutions is an organization rather than a
        # user, which repository discovery handles through its own GraphQL
        # branch, so it is worth pinning down alongside the two accounts.
        # daliana907 publishes three Spanish add-ons that the official store
        # does not carry.
        by_login = {
            spec["login"].casefold(): spec
            for spec in mirror._load_github_owners()
        }
        for login in ("javidominguez", "mltony", "accessolutions", "daliana907"):
            with self.subTest(login=login):
                self.assertIn(login, by_login)

    def test_every_author_requires_forks_to_be_newer_by_default(self):
        # "No forks unless the fork is newer" is the rule for every GitHub
        # source. An owner may still opt out the stricter way, by dropping
        # forks entirely (fork_policy: exclude).
        for spec in mirror._load_github_owners():
            with self.subTest(login=spec["login"]):
                self.assertIn(
                    spec.get("fork_policy", "newer-release-only"),
                    ("newer-release-only", "exclude"),
                )

    def test_owner_can_exclude_all_forks(self):
        response = {
            "owner0": {
                "repositories": {
                    "nodes": [
                        {
                            "nameWithOwner": "example/contribution",
                            "isFork": True,
                            "parent": {"nameWithOwner": "upstream/original"},
                        },
                        {"nameWithOwner": "example/original", "isFork": False},
                    ],
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                }
            }
        }
        with mock.patch.object(mirror, "_github_graphql", return_value=response):
            repositories, fork_parents = mirror._github_owner_repository_names(
                [{"login": "example", "fork_policy": "exclude"}]
            )

        self.assertEqual({"example/original"}, repositories)
        self.assertEqual({}, fork_parents)

    def test_newer_fork_release_is_kept(self):
        candidate = {
            "repo": "example/forked",
            "asset_name": "example-2.0.nvda-addon",
            "release_tag": "v2.0",
        }
        kept, _states, rejected = mirror._filter_fork_candidates(
            [candidate],
            {"example/forked": "upstream/original"},
            {"upstream/original": {"latest_version": [1, 5, 0]}},
            {},
        )

        self.assertEqual([candidate], kept)
        self.assertEqual([], rejected)

    def test_rate_limited_fork_parent_reuses_verified_state_only(self):
        candidate = {
            "repo": "example/forked",
            "asset_name": "example-2.0.nvda-addon",
            "release_tag": "v2.0",
        }

        def limited(repo, previous_state=None):
            raise httpError("https://api.github.invalid", 403, "rate limit")

        with mock.patch.object(mirror, "_github_release_asset_state",
                               side_effect=limited):
            kept, _states, _rejected = mirror._filter_fork_candidates(
                [candidate], {"example/forked": "upstream/original"}, {},
                {"upstream/original": {"candidates": [], "latest_version": [1, 5, 0]}},
            )
            self.assertEqual([candidate], kept)
            kept, _states, rejected = mirror._filter_fork_candidates(
                [candidate], {"example/forked": "upstream/original"}, {},
                {"upstream/original": {"etag": '"e"'}},
            )
            self.assertEqual([], kept)
            self.assertEqual(1, len(rejected))

    def test_equal_or_older_fork_release_is_rejected(self):
        candidate = {
            "repo": "example/forked",
            "asset_name": "example-1.5.nvda-addon",
            "release_tag": "v1.5",
        }
        kept, _states, rejected = mirror._filter_fork_candidates(
            [candidate],
            {"example/forked": "upstream/original"},
            {"upstream/original": {"latest_version": [1, 5, 0]}},
            {},
        )

        self.assertEqual([], kept)
        self.assertEqual(1, len(rejected))
        self.assertIn("is not newer", rejected[0]["reason"])

    def test_unchanged_release_reuses_conditional_cache(self):
        candidate = {
            "repo": "example/addon",
            "asset_name": "addon-1.0.nvda-addon",
        }
        state = {"etag": '"release-etag"', "candidates": [candidate]}
        with mock.patch.object(
            mirror,
            "_github_json_conditional",
            return_value=(None, '"release-etag"', True),
        ):
            candidates, updated_state = mirror._github_release_asset_state(
                "example/addon",
                state,
            )

        self.assertEqual([candidate], candidates)
        self.assertIs(state, updated_state)

    def test_releaseless_repo_picks_newest_committed_build(self):
        def conditional(url, etag=None, timeout=120):
            if url.endswith(f"/releases?per_page={mirror.GITHUB_RELEASE_PAGE}"):
                return [], '"release-etag"', False
            if "/git/trees/" in url and url.endswith("?recursive=1"):
                return {
                    "tree": [
                        {"type": "blob", "path": "dist/demo-1.0.nvda-addon",
                         "sha": "blob-10"},
                        {"type": "blob", "path": "dist/demo-2.0.nvda-addon",
                         "sha": "blob-20"},
                        {"type": "blob", "path": "dist/dev/demo-2.1-dev1.nvda-addon",
                         "sha": "blob-21"},
                        {"type": "blob", "path": "addon/globalPlugins/demo.py",
                         "sha": "blob-py"},
                    ],
                }, '"tree-etag"', False
            raise AssertionError(f"unexpected conditional URL: {url}")

        calls = []

        def repos_meta(url, timeout=120):
            calls.append(url)
            if url.endswith(f"/releases?per_page={mirror.GITHUB_RELEASE_PAGE}"):
                raise AssertionError("releases are read conditionally")
            if url.endswith("/git/trees/main?recursive=1"):
                raise AssertionError("trees are read conditionally")
            return {"default_branch": "main"}

        with mock.patch.object(
            mirror, "_github_json_conditional", side_effect=conditional
        ), mock.patch.object(mirror, "_github_json", side_effect=repos_meta):
            candidates, state = mirror._github_release_asset_state("example/addon")

        self.assertEqual(
            [
                ("demo-2.0.nvda-addon",
                 "https://raw.githubusercontent.com/example/addon/main/dist/demo-2.0.nvda-addon"),
                ("demo-2.1-dev1.nvda-addon",
                 "https://raw.githubusercontent.com/example/addon/main/dist/dev/demo-2.1-dev1.nvda-addon"),
            ],
            [(c["asset_name"], c["download_url"]) for c in candidates],
        )
        self.assertEqual('"tree-etag"', state["tree_etag"])
        self.assertEqual("main", state["default_branch"])
        self.assertEqual(candidates, state["committed_candidates"])
        self.assertIn("demo-2.0.nvda-addon#blob-20", candidates[0]["cache_key"])

    def test_releases_with_assets_never_walk_the_tree(self):
        releases = [{
            "tag_name": "v1.0",
            "prerelease": False,
            "draft": False,
            "published_at": "2026-01-01T00:00:00Z",
            "assets": [{
                "name": "demo-1.0.nvda-addon",
                "browser_download_url": "https://example.invalid/demo-1.0.nvda-addon",
            }],
        }]
        with mock.patch.object(
            mirror, "_github_json_conditional",
            return_value=(releases, '"release-etag"', False),
        ), mock.patch.object(
            mirror, "_github_json",
            side_effect=AssertionError("metadata must not be read"),
        ) as repos_meta:
            candidates, state = mirror._github_release_asset_state("example/addon")

        self.assertEqual(1, len(candidates))
        self.assertEqual("demo-1.0.nvda-addon", candidates[0]["asset_name"])
        repos_meta.assert_not_called()
        self.assertNotIn("tree_etag", state)

    def test_committed_builds_reused_on_tree_not_modified(self):
        candidate = {
            "repo": "example/addon",
            "asset_name": "demo-2.0.nvda-addon",
            "download_url": "https://raw.githubusercontent.com/example/addon/main/dist/demo-2.0.nvda-addon",
        }
        state = {
            "etag": '"release-etag"',
            "candidates": [],
            "latest_version": [0, 0, 0],
            "committed_candidates": [candidate],
            "tree_etag": '"tree-etag"',
            "default_branch": "main",
        }

        def conditional(url, etag=None, timeout=120):
            if url.endswith(f"/releases?per_page={mirror.GITHUB_RELEASE_PAGE}"):
                return None, '"release-etag"', True
            return None, '"tree-etag"', True

        with mock.patch.object(
            mirror, "_github_json_conditional", side_effect=conditional
        ), mock.patch.object(
            mirror, "_github_json",
            side_effect=AssertionError("cached branch must not be re-read"),
        ):
            candidates, updated_state = mirror._github_release_asset_state(
                "example/addon",
                state,
            )

        self.assertEqual([candidate], candidates)
        self.assertEqual('"tree-etag"', updated_state["tree_etag"])
        self.assertEqual("main", updated_state["default_branch"])

    def test_unchanged_releases_still_scan_legacy_states(self):
        def conditional(url, etag=None, timeout=120):
            if url.endswith(f"/releases?per_page={mirror.GITHUB_RELEASE_PAGE}"):
                return None, '"release-etag"', True
            return {
                "tree": [
                    {"type": "blob", "path": "dist/demo-1.0.nvda-addon",
                     "sha": "blob-10"},
                    {"type": "blob", "path": "dist/demo-2.0.nvda-addon",
                     "sha": "blob-20"},
                ],
            }, '"tree-etag"', False

        legacy = {
            "etag": '"release-etag"',
            "candidates": [],
            "latest_version": [0, 0, 0],
        }
        with mock.patch.object(
            mirror, "_github_json_conditional", side_effect=conditional
        ), mock.patch.object(
            mirror, "_github_json", return_value={"default_branch": "main"}
        ):
            candidates, state = mirror._github_release_asset_state(
                "example/addon",
                legacy,
            )

        self.assertEqual(
            ["demo-2.0.nvda-addon"],
            [c["asset_name"] for c in candidates],
        )
        self.assertEqual('"tree-etag"', state["tree_etag"])
        self.assertEqual("main", state["default_branch"])

    def test_empty_repository_reports_no_committed_builds(self):
        def conditional(url, etag=None, timeout=120):
            if url.endswith(f"/releases?per_page={mirror.GITHUB_RELEASE_PAGE}"):
                return [], '"release-etag"', False
            raise httpError(url, 404, "no branch")

        with mock.patch.object(
            mirror, "_github_json_conditional", side_effect=conditional
        ), mock.patch.object(
            mirror, "_github_json", return_value={"default_branch": "main"}
        ):
            candidates, state = mirror._github_release_asset_state("example/empty")

        self.assertEqual([], candidates)
        self.assertEqual([], state["committed_candidates"])
        self.assertIsNone(state["tree_etag"])
        self.assertNotIn("default_branch", state)

    def test_dropped_github_connection_is_retried(self):
        attempts = []

        def open_url(request, timeout=None):
            attempts.append(request.full_url)
            if len(attempts) < 3:
                raise http.client.RemoteDisconnected(
                    "Remote end closed connection without response"
                )
            return FakeHTTPResponse(b'[{"tag_name": "v1.0"}]')

        with mock.patch.object(mirror, "urlopen", side_effect=open_url), \
                mock.patch.object(mirror.time, "sleep"):
            releases, _etag, not_modified = mirror._github_json_conditional(
                "https://api.github.invalid/repos/example/addon/releases"
            )

        self.assertEqual(3, len(attempts))
        self.assertFalse(not_modified)
        self.assertEqual([{"tag_name": "v1.0"}], releases)

    def test_persistent_dropped_connection_still_stops_publication(self):
        closed = http.client.RemoteDisconnected("Remote end closed connection")

        with mock.patch.object(mirror, "urlopen", side_effect=closed), \
                mock.patch.object(mirror.time, "sleep"):
            with self.assertRaises(http.client.RemoteDisconnected):
                mirror._github_json_conditional(
                    "https://api.github.invalid/repos/example/addon/releases"
                )

    def test_unretryable_http_status_is_raised_immediately(self):
        attempts = []

        def open_url(request, timeout=None):
            attempts.append(request.full_url)
            raise httpError(request.full_url, 404, "Not Found")

        with mock.patch.object(mirror, "urlopen", side_effect=open_url), \
                mock.patch.object(mirror.time, "sleep"):
            with self.assertRaises(HTTPError):
                mirror._github_json_conditional(
                    "https://api.github.invalid/repos/example/addon/releases"
                )

        self.assertEqual(1, len(attempts))

    def test_asset_families_ignore_version_suffixes(self):
        self.assertEqual("brailab", mirror._asset_family("brailab-3.1.5.nvda-addon"))
        self.assertEqual(
            "pctalker_pc_speaker_hungarian_demo",
            mirror._asset_family(
                "PCTALKER_PC_SPEAKER_Hungarian_DEMO_0.2.5.1.nvda-addon"
            ),
        )
        self.assertEqual(
            "tgspeechbox",
            mirror._asset_family("TGSpeechBox-v310b802.nvda-addon"),
        )

    def test_multiple_addon_families_survive_one_repository(self):
        releases = [
            {
                "isDraft": False,
                "isPrerelease": False,
                "tagName": "v2",
                "releaseAssets": {
                    "nodes": [
                        {"name": "brailab-3.1.5.nvda-addon", "downloadUrl": "https://a"},
                        {"name": "brailabEmulated-3.2.2.nvda-addon", "downloadUrl": "https://b"},
                        {"name": "readme.txt", "downloadUrl": "https://c"},
                    ]
                },
            }
        ]
        candidates = mirror._release_asset_candidates_from_records(
            "example/Brailab", releases
        )

        self.assertEqual(2, len(candidates))
        self.assertEqual(
            {"brailab-3.1.5.nvda-addon", "brailabEmulated-3.2.2.nvda-addon"},
            {candidate["asset_name"] for candidate in candidates},
        )

    def test_first_release_is_known_only_from_a_whole_history(self):
        def release(tag, published, asset):
            return {
                "tag_name": tag, "published_at": published,
                "html_url": f"https://github.com/example/demo/releases/tag/{tag}",
                "assets": [{"name": asset, "browser_download_url": f"https://dl/{asset}"}],
            }
        releases = [
            release("v2", "2026-05-01T00:00:00Z", "demo-2.0.nvda-addon"),
            release("v1", "2023-02-03T00:00:00Z", "demo-1.0.nvda-addon"),
        ]
        releases[0]["assets"][0]["download_count"] = 0
        (candidate,) = mirror._release_asset_candidates_from_records(
            "example/demo", releases, page_size=mirror.GITHUB_RELEASE_PAGE
        )
        self.assertEqual(0, candidate["asset_download_count"])
        self.assertEqual("2023-02-03T00:00:00Z", candidate["first_published_at"])
        self.assertTrue(candidate["first_release_url"].endswith("/tag/v1"))
        self.assertFalse(mirror._needs_release_history({"candidates": [candidate]}))

        # A full page may hide older releases: no date rather than a wrong one.
        (full,) = mirror._release_asset_candidates_from_records(
            "example/demo", releases, page_size=len(releases)
        )
        self.assertIsNone(full["first_published_at"])
        self.assertFalse(mirror._needs_release_history({"candidates": [full]}))
        legacy = {k: v for k, v in full.items() if not k.startswith("first_")}
        self.assertTrue(mirror._needs_release_history({"candidates": [legacy]}))

        entries = [{"name": "demo", "download_url": candidate["download_url"]}]
        mirror._attach_release_metadata(entries, [candidate])
        self.assertEqual(0, entries[0]["asset_download_count"])
        winner = {"name": "Demo", "download_url": "https://bestmidi/demo.nvda-addon"}
        mirror.carry_first_publication(entries + [winner], [winner])
        self.assertEqual(entries[0]["first_published_ms"], winner["first_published_ms"])
        obj = mirror.transform(dict(winner, version="2.0"), "0" * 64)
        self.assertEqual(
            mirror.parse_iso8601_to_ms("2023-02-03T00:00:00Z"), obj["originalPublicationTime"]
        )
        self.assertEqual(candidate["first_release_url"], obj["originalPublicationSource"])
        self.assertNotIn("originalPublicationTime", mirror.transform({"name": "x", "version": "1"}, "0" * 64))

    def test_bundle_requires_root_manifest(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("not-an-addon.txt", "no manifest")
        candidate = {
            "repo": "example/not-an-addon",
            "channel": "stable",
            "asset_name": "fake.nvda-addon",
            "download_url": "https://example.invalid/fake.nvda-addon",
            "release_tag": "v1",
            "published_at": None,
            "changelog": "",
        }

        with mock.patch.object(mirror, "http_get", return_value=stream.getvalue()):
            with self.assertRaises(ValueError):
                mirror._github_asset_entry(candidate)


class BestMidiTests(unittest.TestCase):
    def test_newer_asset_filename_repairs_stale_catalog_version(self):
        source = {
            "addons": [
                {
                    "name": "edgeReader",
                    "version": "1.2.4",
                    "download_name": "edgeReader-1.2.6.nvda-addon",
                    "download_url": "https://example.invalid/edgeReader-1.2.6.nvda-addon",
                }
            ]
        }
        with mock.patch.object(mirror, "http_get_json", return_value=source):
            self.assertEqual("1.2.6", mirror.fetch_bestmidi()[0]["version"])

    def test_linux_build_is_swapped_for_windows_sibling(self):
        base = "https://github.com/hozosch/Reloq-C/releases/download/v2.1.3/"
        source = {
            "addons": [
                {
                    "name": "Eloquence C",
                    "version": "0.1.5",
                    "download_name": "reloq-c-synth-linux-x64-2.1.3.nvda-addon",
                    "download_url": base + "reloq-c-synth-linux-x64-2.1.3.nvda-addon",
                }
            ]
        }
        with mock.patch.object(mirror, "http_get_json", return_value=source):
            entry = mirror.fetch_bestmidi()[0]
        self.assertEqual(base + "reloq-c-synth-x64-2.1.3.nvda-addon", entry["download_url"])
        self.assertEqual("2.1.3", entry["version"])

    def test_release_records_skip_linux_build(self):
        assets = [
            {"name": n, "browser_download_url": "https://example.invalid/" + n}
            for n in ("reloq-c-synth-linux-x64-2.1.3.nvda-addon",
                      "reloq-c-synth-x64-2.1.3.nvda-addon")
        ]
        selected = mirror._release_asset_candidates_from_records(
            "hozosch/Reloq-C", [{"tag_name": "v2.1.3", "assets": assets}])
        names = [c["asset_name"] for c in selected]
        self.assertEqual(["reloq-c-synth-x64-2.1.3.nvda-addon"], names)

    def test_release_records_skip_linda_build(self):
        """Linda is NVDA on Linux; its x86_64 build must not reach Windows users."""
        assets = [{"name": "phonon-linda-x86_64.nvda-addon",
                   "browser_download_url": "https://example.invalid/p"}]
        self.assertEqual([], mirror._release_asset_candidates_from_records(
            "masonasons/phonon-linux", [{"tag_name": "latest", "assets": assets}]))


class TranslationTests(unittest.TestCase):
    def test_edge_reader_description_is_english(self):
        translations = mirror.load_translations()
        description = translations["edgeReader"]["description"]

        self.assertIn("automatically saves any text", description)
        self.assertNotRegex(description, r"[\u0400-\u04ff]")

    def test_calendar_changelog_is_english(self):
        translations = mirror.load_translations()
        self.assertEqual(
            "Release notes are not available in English.",
            translations["Calendar"]["changelog"],
        )

    def test_untranslated_release_notes_get_english_fallback(self):
        old_translations = mirror.TRANSLATIONS
        mirror.TRANSLATIONS = {}
        entry = {
            "name": "exampleAddon",
            "changelog": "Исправлена ошибка.",
        }
        try:
            mirror._translate_entry(entry)
        finally:
            mirror.TRANSLATIONS = old_translations

        self.assertEqual(
            "Release notes are not available in English.",
            entry["changelog"],
        )


    def test_english_release_notes_survive(self):
        """English notes were wiped by "version" and "correct" matching Spanish.

        ``versi[oo]n`` matched plain "Version" and ``corre[cc][a-z]*`` matched
        "corrected", so hundreds of add-ons that did publish English release
        notes reached the store claiming they had none.
        """
        old_translations = mirror.TRANSLATIONS
        mirror.TRANSLATIONS = {}
        try:
            for changelog in (
                "Version 1.2: added a browse mode command.",
                "Corrected a crash when the list was empty.",
                "Bug corrections and a new setting.",
                "This corrects the reading order of tables.",
                "Added support for newer versions of NVDA.",
            ):
                entry = {"name": "exampleAddon", "changelog": changelog}
                mirror._translate_entry(entry)
                self.assertEqual(changelog, entry["changelog"])
        finally:
            mirror.TRANSLATIONS = old_translations

    def test_non_english_release_notes_are_still_detected(self):
        old_translations = mirror.TRANSLATIONS
        mirror.TRANSLATIONS = {}
        try:
            for changelog in (
                "Versi\u00f3n 1.2 publicada.",
                "Correcci\u00f3n de errores.",
                "Corre\u00e7\u00e3o de bugs e melhorias.",
                "A\u00f1adido soporte para tablas.",
                "Yeni s\u00fcr\u00fcm eklendi.",
                "Perbaikan bug.",
            ):
                entry = {"name": "exampleAddon", "changelog": changelog}
                mirror._translate_entry(entry)
                self.assertEqual(
                    mirror.CHANGELOG_UNAVAILABLE,
                    entry["changelog"],
                    changelog,
                )
        finally:
            mirror.TRANSLATIONS = old_translations

    def test_english_notes_are_borrowed_from_another_source(self):
        """The same add-on reaches the mirror twice, in two languages.

        nvda-addons.ru republishes hundreds of official add-ons in its own
        "Dev" channel with Russian notes. dedupe keys on (addonId, channel),
        so the two never meet and the Russian entry used to be published as
        having no English release notes at all.
        """
        entries = [
            {
                "name": "exampleAddon",
                "source": "official",
                "channel": "stable",
                "changelog": "Added a browse mode command.",
            },
            {
                "name": "exampleAddon",
                "source": "ru",
                "channel": "dev",
                "changelog": "\u0418\u0441\u043f\u0440\u0430\u0432\u043b\u0435\u043d\u0430 \u043e\u0448\u0438\u0431\u043a\u0430.",
            },
        ]
        old_translations = mirror.TRANSLATIONS
        old_index = mirror.ENGLISH_CHANGELOGS
        mirror.TRANSLATIONS = {}
        mirror.ENGLISH_CHANGELOGS = mirror.english_changelogs(entries)
        try:
            russian = dict(entries[1])
            mirror._translate_entry(russian)
            self.assertEqual("Added a browse mode command.", russian["changelog"])
        finally:
            mirror.TRANSLATIONS = old_translations
            mirror.ENGLISH_CHANGELOGS = old_index

    def test_borrowed_notes_prefer_the_more_trusted_source(self):
        entries = [
            {
                "name": "exampleAddon",
                "source": "bestmidi",
                "channel": "stable",
                "changelog": "Repository description.",
            },
            {
                "name": "exampleAddon",
                "source": "official",
                "channel": "stable",
                "changelog": "Reviewed release notes.",
            },
        ]
        self.assertEqual(
            {"exampleAddon": "Reviewed release notes."},
            mirror.english_changelogs(entries),
        )

    def test_borrowing_never_offers_non_english_notes(self):
        entries = [
            {
                "name": "exampleAddon",
                "source": "official",
                "channel": "stable",
                "changelog": "Correcci\u00f3n de errores.",
            },
        ]
        self.assertEqual({}, mirror.english_changelogs(entries))


class UnparseableCatalogVersionTests(unittest.TestCase):
    def test_catalog_entry_without_a_numeric_version_does_not_abort_the_build(self):
        """Trusted catalog entries are published even with free-form versions.

        transform() then indexed sanitize_version() unconditionally, so a
        single malformed official version would have raised TypeError and
        taken the whole publication with it.
        """
        entry = {
            "name": "exampleAddon",
            "summary": "Example",
            "description": "",
            "author": "Example",
            "version": "beta",
            "channel": "stable",
            "source": "official",
            "download_url": "https://example.invalid/example.nvda-addon",
        }
        obj = mirror.transform(entry, "0" * 64)

        self.assertEqual("beta", obj["addonVersionName"])
        self.assertEqual(
            {"major": 0, "minor": 0, "patch": 0},
            obj["addonVersionNumber"],
        )

    def test_no_source_is_rejected_for_a_free_form_version(self):
        """The bundle's manifest.ini, read while hashing, decides the version."""
        for source in mirror.ALL_SOURCES:
            with self.subTest(source=source):
                self.assertIsNone(mirror.reject_reason({
                    "name": "exampleAddon",
                    "version": "unknown",
                    "download_url": "https://example.invalid/example.nvda-addon",
                    "source": source,
                }))

    def test_a_catalog_version_of_zero_is_treated_as_no_version_at_all(self):
        """nvda-addons.ru states "0" for an add-on its own file names 1.1."""
        for stated in ("unknown", "", "0", "0.0", "0.0.0"):
            with self.subTest(version=stated):
                self.assertTrue(mirror.version_is_uninformative(stated))
        for stated in ("1.1", "0.0.1", "2026.08.19"):
            with self.subTest(version=stated):
                self.assertFalse(mirror.version_is_uninformative(stated))

    def test_recovery_never_talks_an_add_on_backwards(self):
        self.assertEqual("2.0", mirror.better_version("unknown", "2.0"))
        self.assertEqual("2.0", mirror.better_version("1.0", "2.0"))
        self.assertIsNone(mirror.better_version("2.0", "1.0"))
        self.assertIsNone(mirror.better_version("2.0", "2.0"))
        self.assertIsNone(mirror.better_version("unknown", "0"))
        self.assertIsNone(mirror.better_version("unknown", "still-not-a-version"))
        self.assertIsNone(mirror.better_version("unknown", None))

    def test_a_version_is_recovered_from_the_file_name_without_downloading(self):
        entries = [
            {"name": "codeFactoryOnlineTTS", "version": "0", "download_url":
             "https://nvda.ru/uploads/addons/CodeFactoryOnlineTTS-V.1.1.nvda-addon"},
            {"name": "spaced", "version": "unknown", "download_url":
             "https://example.invalid/files/My%20Addon-2.3.4.nvda-addon"},
            {"name": "alreadyKnown", "version": "3.0", "download_url":
             "https://example.invalid/alreadyKnown-1.0.nvda-addon"},
            {"name": "noVersionAnywhere", "version": "unknown", "download_url":
             "https://example.invalid/noVersionAnywhere.nvda-addon"},
        ]
        self.assertEqual(2, mirror.recover_uninformative_versions(entries))
        self.assertEqual("1.1", entries[0]["version"])
        self.assertEqual("2.3.4", entries[1]["version"])
        self.assertEqual("3.0", entries[2]["version"])
        self.assertEqual("unknown", entries[3]["version"])

    def test_a_release_stating_no_numeric_version_still_shows_its_manifest_text(self):
        """Falling back to the asset filename published the add-on id as a version."""
        self.assertEqual(
            "rolling",
            mirror._select_pinned_version("rolling", "bible.nvda-addon", ""),
        )

    def test_voice_packs_remain_excluded_from_the_russian_catalog(self):
        self.assertEqual(
            "voice/data pack (skipped)",
            mirror.reject_reason({
                "name": "exampleVoice",
                "version": "current",
                "download_url": "https://example.invalid/example.nvda-addon",
                "source": "ru",
                "category": "synth-voice",
            }),
        )


    def test_a_link_that_is_not_http_is_rejected_before_any_download(self):
        """A schemeless link crashed the build; file:// read the build host's disk."""
        for url in ("nvda.ru/x.nvda-addon", "file:///etc/passwd", "ftp://example.invalid/x"):
            with self.subTest(url=url):
                self.assertEqual("download URL is not http(s)", mirror.reject_reason({
                    "name": "exampleAddon", "version": "1.0",
                    "download_url": url, "source": "ru",
                }))
        self.assertIsNone(mirror.reject_reason({
            "name": "exampleAddon", "version": "1.0",
            "download_url": "HTTP://example.invalid/x.nvda-addon", "source": "ru",
        }))


class ChannelDuplicateTests(unittest.TestCase):
    def _entry(self, channel, version, source="ru"):
        return {
            "name": "exampleAddon",
            "channel": channel,
            "version": version,
            "source": source,
        }

    def test_dev_row_with_the_stable_version_is_dropped(self):
        entries = [
            self._entry("stable", "1.8", source="github_owner"),
            self._entry("dev", "1.8"),
        ]
        kept, rejected = mirror.drop_redundant_channel_duplicates(entries)

        self.assertEqual(["stable"], [entry["channel"] for entry in kept])
        self.assertEqual(1, len(rejected))
        self.assertEqual("exampleAddon", rejected[0]["addonId"])
        self.assertIn("stable channel", rejected[0]["reason"])
        self.assertIn("dev", rejected[0]["reason"])

    def test_a_genuinely_newer_dev_row_is_kept(self):
        entries = [
            self._entry("stable", "1.8", source="github_owner"),
            self._entry("dev", "1.9"),
        ]
        kept, rejected = mirror.drop_redundant_channel_duplicates(entries)

        self.assertEqual(["stable", "dev"], [entry["channel"] for entry in kept])
        self.assertEqual([], rejected)

    def test_the_same_release_spelled_differently_still_collapses(self):
        """NVDA compares the numbers, so the mirror must too.

        The official store publishes "2026.05.03" where nvda-addons.ru
        republishes the identical release as "2026.5.3".
        """
        entries = [
            self._entry("stable", "2026.05.03", source="official"),
            self._entry("dev", "2026.5.3"),
        ]
        kept, _rejected = mirror.drop_redundant_channel_duplicates(entries)

        self.assertEqual(["stable"], [entry["channel"] for entry in kept])

    def test_beta_matching_stable_collapses_too(self):
        entries = [
            self._entry("stable", "3.0", source="official"),
            self._entry("beta", "3.0", source="official"),
        ]
        kept, rejected = mirror.drop_redundant_channel_duplicates(entries)

        self.assertEqual(["stable"], [entry["channel"] for entry in kept])
        self.assertIn("beta", rejected[0]["reason"])

    def test_a_dev_only_add_on_survives(self):
        entries = [self._entry("dev", "0.4")]
        kept, rejected = mirror.drop_redundant_channel_duplicates(entries)

        self.assertEqual(entries, kept)
        self.assertEqual([], rejected)

    def test_other_add_ons_do_not_suppress_each_other(self):
        entries = [
            {"name": "one", "channel": "stable", "version": "2.0", "source": "official"},
            {"name": "two", "channel": "dev", "version": "2.0", "source": "ru"},
        ]
        kept, rejected = mirror.drop_redundant_channel_duplicates(entries)

        self.assertEqual(entries, kept)
        self.assertEqual([], rejected)

    def test_matching_is_case_insensitive_like_dedupe(self):
        entries = [
            {"name": "ExampleAddon", "channel": "stable", "version": "1.0", "source": "official"},
            {"name": "exampleaddon", "channel": "dev", "version": "1.0", "source": "ru"},
        ]
        kept, rejected = mirror.drop_redundant_channel_duplicates(entries)

        self.assertEqual(["ExampleAddon"], [entry["name"] for entry in kept])
        self.assertEqual(1, len(rejected))

    def test_an_older_dev_build_numbered_above_stable_is_dropped(self):
        """ColumnsReview: 2022's "20221104-dev" outranks 2026's 5.7.0 in NVDA."""
        stable = self._entry("stable", "5.7.0", source="github_owner")
        stable["submission_ms"] = 1783356106000
        dev = self._entry("dev", "20221104-dev", source="github_owner")
        dev["submission_ms"] = 1667580705000
        kept, rejected = mirror.drop_redundant_channel_duplicates([stable, dev])

        self.assertEqual([stable], kept)
        self.assertIn("predates the stable release", rejected[0]["reason"])

    def test_a_newer_dev_build_numbered_above_stable_is_kept(self):
        stable = self._entry("stable", "5.7.0", source="github_owner")
        stable["submission_ms"] = 1667580705000
        dev = self._entry("dev", "20261104-dev", source="github_owner")
        dev["submission_ms"] = 1783356106000
        kept, rejected = mirror.drop_redundant_channel_duplicates([stable, dev])

        self.assertEqual([stable, dev], kept)
        self.assertEqual([], rejected)

    def test_bestmidi_push_time_is_not_a_stable_release_date(self):
        stable = self._entry("stable", "1.0", source="bestmidi")
        stable["submission_ms"] = 1783356106000
        dev = self._entry("dev", "1.1", source="github_owner")
        dev["submission_ms"] = 1667580705000
        kept, rejected = mirror.drop_redundant_channel_duplicates([stable, dev])

        self.assertEqual([stable, dev], kept)
        self.assertEqual([], rejected)


class HelperSafetyTests(unittest.TestCase):
    def test_helper_does_not_replace_nvda_data_manager_singleton(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "helper",
            "globalPlugins",
            "addonStoreMirror.py",
        )
        with open(path, "r", encoding="utf-8") as helper_file:
            source = helper_file.read()

        self.assertNotIn("dataManager.initialize()", source)
        self.assertIn("dataManager.addonDataManager", source)


class ManifestParsingTests(unittest.TestCase):
    def test_multiline_triple_quoted_value_is_read_in_full(self):
        manifest = (
            'name = x\n'
            'description = """First line\n'
            'second line\n'
            'third."""\n'
            'version = 1.0\n'
        )
        self.assertEqual(
            "First line\nsecond line\nthird.",
            mirror._manifest_value(manifest, "description"),
        )
        self.assertEqual("1.0", mirror._manifest_value(manifest, "version"))

    def test_single_line_quoting_is_still_removed(self):
        manifest = 'summary = """Nice"""\nauthor = "Me"\ndescription = """"""\n'
        self.assertEqual("Nice", mirror._manifest_value(manifest, "summary"))
        self.assertEqual("Me", mirror._manifest_value(manifest, "author"))
        self.assertEqual("", mirror._manifest_value(manifest, "description"))

    def test_pinned_rename_survives_a_bom(self):
        bundle = io.BytesIO()
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr(
                "manifest.ini",
                "﻿name = original\nsummary = S\nversion = 1.2\n".encode("utf-8"),
            )
        releases = [{
            "prerelease": False,
            "tag_name": "v1.2",
            "name": "1.2",
            "assets": [{"name": "x-1.2.nvda-addon",
                        "browser_download_url": "https://example.org/x"}],
        }]
        with mock.patch.object(
            mirror, "http_get", return_value=json.dumps(releases).encode("utf-8"),
        ), mock.patch.object(
            mirror, "cached_pinned_bundle", return_value=bundle.getvalue(),
        ):
            [entry] = mirror._fetch_one_pinned(
                {"fork_policy": "include"}, "owner/x", "renamedId",
            )
        with zipfile.ZipFile(io.BytesIO(entry["_patched_bytes"])) as archive:
            manifest = archive.read("manifest.ini").decode("utf-8-sig")
        self.assertEqual("renamedId", mirror._manifest_name(manifest))


class DeadDownloadTests(unittest.TestCase):
    def test_entry_on_a_deleted_account_gives_way_to_a_live_copy(self):
        dead = {"name": "clipSaver", "source": "official", "sha256": "a" * 64,
                "download_url": "https://github.com/INTEGRUMART/clipsaver/v5.nvda-addon"}
        live = {"name": "clipSaver", "source": "ru",
                "download_url": "https://nvda.ru/uploads/addons/ClipSaver-V.5.0.nvda-addon"}
        kept, rejected = mirror.drop_dead_downloads([dead, live])
        self.assertEqual([live], kept)
        self.assertEqual("clipSaver", rejected[0]["addonId"])
        self.assertEqual("official", rejected[0]["source"])
        self.assertIn("no longer exists", rejected[0]["reason"])


class BlockedEntriesTests(unittest.TestCase):
    BLOCKED = [{"name": "Hacking by addon", "reason": "troll bundle"}]

    def test_blocked_addon_is_dropped_from_every_source(self):
        entries = [
            {"name": "Hacking by addon", "source": "ru"},
            {"name": "Hacking by addon", "source": "pinned"},
            {"name": "Innocent", "source": "ru"},
        ]
        kept, rejected = mirror.drop_blocked_entries(entries, self.BLOCKED)
        self.assertEqual([e["name"] for e in kept], ["Innocent"])
        self.assertEqual(len(rejected), 2)
        self.assertIn("blocked (safety): troll bundle", rejected[0]["reason"])

    def test_matching_ignores_case(self):
        entries = [{"name": "HACKING BY ADDON", "source": "bestmidi"}]
        kept, rejected = mirror.drop_blocked_entries(entries, self.BLOCKED)
        self.assertEqual(kept, [])
        self.assertEqual(len(rejected), 1)

    def test_empty_blocklist_keeps_everything(self):
        entries = [{"name": "Hacking by addon", "source": "ru"}]
        kept, rejected = mirror.drop_blocked_entries(entries, [])
        self.assertEqual(kept, entries)
        self.assertEqual(rejected, [])

    def test_loader_reads_specs_and_tolerates_a_missing_file(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "blocked.json"
            self.assertEqual(mirror._load_blocked(str(path)), [])
            path.write_text(json.dumps({"blocked": self.BLOCKED}), encoding="utf-8")
            self.assertEqual(mirror._load_blocked(str(path)), self.BLOCKED)


if __name__ == "__main__":
    unittest.main()
