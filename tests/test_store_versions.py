import unittest
import sys
from types import SimpleNamespace
from unittest import mock

import mirror
from helper.globalPlugins import _addonStoreVersions as versions


class UpdateVersionTests(unittest.TestCase):
    def test_store_and_background_checks_use_release_order(self):
        def native(available, installed):
            return None

        status = SimpleNamespace(_canUpdateAddon=native)
        manager = SimpleNamespace(_canUpdateAddon=native)
        class InstalledStoreModel(SimpleNamespace):
            pass

        versions.patchVersionComparison(status, manager, setattr, InstalledStoreModel)
        for compare in (status._canUpdateAddon, manager._canUpdateAddon):
            for installed, available, expected in (
                ("2.2.2-dev2", "2.2.1", False),
                ("2.2.2-dev2", "2.2.2-dev2", False),
                ("2.2.2-dev2", "2.2.2-dev10", True),
                ("2.2.2-beta1", "2.2.2-dev10", False),
                ("2.2.2-beta1", "2.2.2-rc1", True),
                ("2.2.2-rc1", "2.2.2", True),
                ("2.2.2", "2.2.3-dev1", True),
                ("2.2.2", "2.2.2-beta1", False),
                ("v2.2", "2.2.0", False),
                ("2.2.2.7", "2.2.2.8", True),
                ("local", "2.2.2", None),
            ):
                with self.subTest(installed=installed, available=available):
                    candidate = SimpleNamespace(addonVersionName=available)
                    self.assertIs(expected, compare(candidate, SimpleNamespace(version=installed)))
                    self.assertIs(
                        expected, compare(candidate, SimpleNamespace(addonVersionName=installed)),
                    )
            self.assertFalse(compare(
                SimpleNamespace(addonVersionName="2.2.1"),
                InstalledStoreModel(
                    addonVersionName="2.2.0",
                    _addonHandlerModel=SimpleNamespace(version="2.2.2-dev2"),
                ),
            ))

    def test_only_older_compatible_stable_versions_can_be_chosen_manually(self):
        model = SimpleNamespace(
            channel=SimpleNamespace(value="stable"), addonVersionName="2.2.1",
            _addonHandlerModel=SimpleNamespace(version="2.2.2-dev2"),
            isCompatible=True, isPendingRemove=False, _anyPendingInstallForId=False,
        )
        self.assertTrue(versions.isOlderStable(model))
        model.channel.value = "beta"
        self.assertFalse(versions.isOlderStable(model))
        model.channel.value = "stable"
        model.isCompatible = False
        self.assertFalse(versions.isOlderStable(model))
        model.isCompatible = True
        model.addonVersionName = "2.2.2"
        self.assertFalse(versions.isOlderStable(model))

    def test_available_tab_requires_confirmation_and_updatable_hides_migration(self):
        model = SimpleNamespace(
            channel=SimpleNamespace(value="stable"), addonVersionName="2.2.1",
            _addonHandlerModel=SimpleNamespace(version="2.2.2-dev2"),
            isCompatible=True, isPendingRemove=False, _anyPendingInstallForId=False,
            displayName="Eloquence C",
        )
        item = SimpleNamespace(model=model, status="installed")
        migration = SimpleNamespace(status="migration")

        class Store:
            _filteredStatusKey = "available"
            listVM = SimpleNamespace(getSelection=lambda: item)
            getAddon = mock.Mock()

            def _makeActionsList(self):
                return []

            def _createListItemVMs(self):
                return [item, migration]

        native = mock.Mock(return_value=None)
        status = SimpleNamespace(
            _canUpdateAddon=native,
            _StatusFilterKey=SimpleNamespace(AVAILABLE="available", UPDATE="update"),
            AvailableAddonStatus=SimpleNamespace(REPLACE_SIDE_LOAD="migration"),
            _installingStatuses=set(),
        )
        messageBox = mock.Mock(side_effect=["no", "yes"])
        with mock.patch.dict(sys.modules, {
            "addonStore.models.addon": SimpleNamespace(InstalledAddonStoreModel=type(None)),
            "gui.addonStoreGui.viewModels.action": SimpleNamespace(AddonActionVM=SimpleNamespace),
            "gui": SimpleNamespace(messageBox=messageBox),
            "wx": SimpleNamespace(YES_NO=1, NO_DEFAULT=2, ICON_WARNING=4, YES="yes"),
        }):
            versions.install(status, SimpleNamespace(_canUpdateAddon=native),
                             SimpleNamespace(AddonStoreVM=Store), setattr)
            store = Store()
            action, = store._makeActionsList()
            self.assertTrue(action.validCheck(item))
            action.actionHandler(item)
            store.getAddon.assert_not_called()
            self.assertIn("2.2.2-dev2", messageBox.call_args.args[0])
            self.assertIn("2.2.1", messageBox.call_args.args[0])
            self.assertEqual(7, messageBox.call_args.args[2])
            action.actionHandler(item)
            store.getAddon.assert_called_once_with(item)
            self.assertEqual([item, migration], store._createListItemVMs())
            store._filteredStatusKey = "update"
            self.assertFalse(action.validCheck(item))
            self.assertEqual([item], store._createListItemVMs())


class CatalogVersionTests(unittest.TestCase):
    def test_russian_feed_keeps_latest_link_per_channel(self):
        source = [{"name": "example", "links": [
            {"version": "2.2.1", "channel": "dev", "link": "https://example.invalid/stable"},
            {"version": "2.2.2-dev2", "channel": "dev", "link": "https://example.invalid/dev2"},
            {"version": "2.2.2-dev10", "channel": "dev", "link": "https://example.invalid/dev10"},
            {"version": "2.2.2-beta1", "channel": "beta", "link": "https://example.invalid/beta"},
        ]}]
        with mock.patch.object(mirror, "http_get_json", return_value=source):
            entries = mirror.fetch_ru()
        self.assertEqual(
            {"stable": "2.2.1", "dev": "2.2.2-dev10", "beta": "2.2.2-beta1"},
            {entry["channel"]: entry["version"] for entry in entries},
        )

    def test_newer_prerelease_survives_and_keeps_its_channel(self):
        def release(version, prerelease=False):
            return {
                "tag_name": f"v{version}", "prerelease": prerelease,
                "assets": [{
                    "name": f"example-{version}.nvda-addon",
                    "browser_download_url": f"https://example.invalid/{version}",
                }],
            }

        candidates = mirror._release_asset_candidates_from_records("test/example", [
            release("2.2.2-dev2"),
            release("2.2.2-dev10"),
            release("2.2.2-beta1", prerelease=True),
            release("2.2.1"),
        ])
        self.assertEqual(
            {"stable": "v2.2.1", "dev": "v2.2.2-dev10", "beta": "v2.2.2-beta1"},
            {entry["channel"]: entry["release_tag"] for entry in candidates},
        )

    def test_dedupe_uses_prerelease_build_number_before_source(self):
        def entry(version, source):
            return {
                "name": "example", "channel": "dev", "version": version, "source": source,
                "download_url": f"https://example.invalid/{version}",
            }

        older = entry("2.2.2-dev2", "official")
        newer = entry("2.2.2-dev10", "bestmidi")
        self.assertEqual([newer], mirror.dedupe([older, newer]))
        self.assertEqual((2, 2, 0), mirror.sanitize_version("2.2-beta10"))
