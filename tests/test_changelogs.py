"""Focused checks for the changelog and source-date adapter."""
import importlib.util
import io
from pathlib import Path
import sys
import types
import unittest
from urllib.error import HTTPError
from unittest import mock


PATH = Path(__file__).resolve().parents[1] / "helper" / "globalPlugins" / "_addonStoreChangelogs.py"
SPEC = importlib.util.spec_from_file_location("addonStoreChangelogs", PATH)
changelogs = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(changelogs)


class Model:
    def __init__(self, **values):
        self.__dict__.update(values)


class ChangelogTests(unittest.TestCase):
    def setUp(self):
        self.securePatch = mock.patch.object(changelogs, "isSecureDesktop", return_value=False)
        self.securePatch.start()
        self.addCleanup(self.securePatch.stop)

    def test_previous_versions_mark_installed_and_offered_versions(self):
        model = Model(addonVersionName="2.0", changelog="Native notes.", URL="https://h/2.0.nvda-addon",
                      _addonHandlerModel=Model(version="1.0"))
        rows = changelogs.historyRows(model, [
            {"version": "2.0", "channel": "stable", "date": 1, "changelog": ""},
            {"version": "1.5", "channel": "beta", "date": 0, "changelog": "Beta notes.", "url": "http://h/x"},
            {"version": "1.0", "channel": "stable", "date": 1700000000000, "changelog": "Old.",
             "url": "https://h/1.0.nvda-addon"},
        ])
        # The offered version downloads the store's own file; plain http is never offered.
        self.assertEqual(rows[0], ("2.0, this version", "Native notes.", "2.0", "https://h/2.0.nvda-addon"))
        self.assertEqual(rows[1], ("1.5, beta", "Beta notes.", "1.5", ""))
        self.assertTrue(rows[2][0].startswith("1.0, ") and rows[2][0].endswith(", installed"))
        self.assertEqual(rows[2][3], "https://h/1.0.nvda-addon")

    def test_previous_versions_say_each_versions_download_count(self):
        model = Model(addonVersionName="2.0", changelog=None, channel=Model(value="stable"),
                      _serrebiAssetDownloadCount=7)
        rows = changelogs.historyRows(model, [
            {"version": "1.0", "channel": "stable", "date": 0, "changelog": "", "downloads": 1},
            {"version": "0.9", "channel": "stable", "date": 0, "changelog": "", "downloads": None},
        ])
        self.assertEqual([row[0] for row in rows],
                         ["2.0, 7 downloads, this version", "1.0, 1 download", "0.9"])

    def test_previous_versions_always_list_the_offered_version(self):
        model = Model(addonVersionName="3.0", changelog=None, channel=Model(value="stable"))
        self.assertEqual(changelogs.historyRows(model, []),
                         [("3.0, this version", "No release notes were published for this version.",
                           "3.0", "")])

    def test_readme_addresses_come_from_the_source_repository(self):
        urls = changelogs.readmeURLs(Model(sourceURL="https://github.com/ragb/virtualReview.git",
                                           homepage=None))
        self.assertEqual(urls[0], "https://raw.githubusercontent.com/ragb/virtualReview/HEAD/README.md")
        self.assertIn("https://raw.githubusercontent.com/ragb/virtualReview/HEAD/readme.md", urls)
        forgejo = changelogs.readmeURLs(Model(sourceURL="https://t.me/x",
                                              homepage="https://git.serrebiradio.com/serrebi/logCollector/"))
        self.assertEqual(forgejo[0], "https://git.serrebiradio.com/api/v1/repos/serrebi/logCollector/raw/README.md")
        for source in ("https://nvda-addons.ru/x", "http://github.com/a/b", "https://github.com/a",
                       "https://[your site]/a/b", None):
            self.assertEqual(changelogs.readmeURLs(Model(sourceURL=source, homepage=None)), [])

    def test_the_first_readme_that_exists_is_read(self):
        asked = []
        def fake(request, timeout=None):
            asked.append(request.full_url)
            if not request.full_url.endswith("/readme.md"):
                raise HTTPError(request.full_url, 404, "Not Found", None, io.BytesIO())
            return io.BytesIO("# Virtual Review\n".encode())
        with mock.patch.object(changelogs, "urlopen", fake):
            self.assertEqual(changelogs.fetchReadme(["https://h/README.md", "https://h/readme.md",
                                                     "https://h/Readme.md"]), "# Virtual Review")
            self.assertEqual(len(asked), 2)
            self.assertIsNone(changelogs.fetchReadme(["https://h/README.md"]))

    def test_a_missing_history_file_is_no_history(self):
        def missing(*_args, **_kwargs):
            raise HTTPError("url", 404, "Not Found", None, io.BytesIO())
        with mock.patch.object(changelogs, "urlopen", missing):
            self.assertEqual(changelogs.fetchHistory("Some Add-on"), [])
        self.assertEqual(changelogs.historyURL("Some Add-on"),
                         "https://nvda.serrebiradio.com/history/some%20add-on.json")

    def test_non_finite_or_boolean_dates_are_unknown(self):
        for value in (True, float("nan"), float("inf"), -1):
            self.assertIsNone(changelogs.releaseTime(Model(_serrebiReleaseTime=value)))
            self.assertIsNone(changelogs.publicationTime(Model(_serrebiOriginalPublicationTime=value)))
            self.assertIsNone(changelogs.updatedTime(Model(submissionTime=value)))

    def test_recent_update_ages_preserve_exact_dates_on_request(self):
        now = 1800000000
        with mock.patch.object(changelogs, "time", return_value=now):
            for age, label in ((0, "Just now"), (60, "1 minute ago"),
                               (8 * 3600, "8 hours ago"), (2 * 86400, "2 days ago")):
                stamp = (now - age) * 1000
                self.assertEqual(label, changelogs.formattedUpdate(stamp))
                self.assertIn(changelogs._formattedDate(stamp),
                              changelogs.formattedUpdate(stamp, exact=True))
            for age in (-60, 7 * 86400):
                stamp = (now - age) * 1000
                self.assertEqual(changelogs._formattedDate(stamp), changelogs.formattedUpdate(stamp))
            self.assertIsNone(changelogs.formattedUpdate(None))

    def test_date_sorting_keeps_unknown_last_and_separates_publication_from_updates(self):
        old = Model(displayName="Old", addonId="old", submissionTime=30,
                    _serrebiOriginalPublicationTime=10)
        new = Model(displayName="New", addonId="new", submissionTime=10,
                    _serrebiOriginalPublicationTime=30)
        unknown = Model(displayName="Unknown", addonId="unknown", submissionTime=None,
                        _serrebiOriginalPublicationTime=None)
        tiedB = Model(displayName="Same", addonId="b", submissionTime=20,
                      _serrebiOriginalPublicationTime=20)
        tiedA = Model(displayName="Same", addonId="a", submissionTime=20,
                      _serrebiOriginalPublicationTime=20)
        models = [unknown, tiedB, old, new, tiedA]
        self.assertEqual(
            [old, tiedA, tiedB, new, unknown],
            sorted(models, key=changelogs.publicationSortKey),
        )
        self.assertEqual(
            [old, tiedA, tiedB, new, unknown],
            sorted(models, key=lambda model: changelogs.sortKey(model, True)),
        )
        self.assertEqual(
            [new, tiedA, tiedB, old, unknown],
            sorted(models, key=lambda model: changelogs.publicationSortKey(model, True)),
        )
        self.assertEqual(
            [new, tiedA, tiedB, old, unknown],
            sorted(models, key=changelogs.sortKey),
        )

    def test_last_updated_choice_mapping_works_with_minimal_and_current_native_choices(self):
        # NVDA's current list includes Rank, while the minimal fixture does not.
        # The two appended choices must be addressed relative to the native list.
        for nativeChoices in (
            ["Name (ascending)", "Name (descending)"],
            ["Rank (ascending)", "Rank (descending)", "Name (ascending)"],
        ):
            class Item:
                def __init__(self, name, published, updated):
                    self.Id = name
                    self.model = Model(displayName=name, addonId=name, submissionTime=updated,
                                       _serrebiOriginalPublicationTime=published)
            class List:
                _columnSortChoices = property(lambda self: nativeChoices)
                def __init__(self):
                    self._addons = {
                        "updatedUnknown": Item("updatedUnknown", 999, None),
                        "publicationUnknown": Item("publicationUnknown", None, 15),
                        "old": Item("old", 1, 10), "new": Item("new", 2, 20),
                    }
                    self._filterString = None; self._reverseSort = False; self._addonsFilteredOrdered = []
                    self.updated = types.SimpleNamespace(notify=lambda: None)
                def _getFilteredSortedIds(self):
                    return getattr(self, "allowed", ["updatedUnknown", "publicationUnknown", "old", "new"])
                def _getAddonFieldText(self, item, field):
                    return getattr(item.model, field.name, "")
                def _updateAddonListing(self): self._addonsFilteredOrdered = self._getFilteredSortedIds()
                def setSortField(self, *_args, **_kwargs): self.nativeCalled = True
            listModule = types.ModuleType("gui.addonStoreGui.viewModels.addonList")
            listModule.AddonListVM = List
            publicationField = types.SimpleNamespace(name="publicationDate", displayString="Publication date")
            listModule.AddonListField = types.SimpleNamespace(publicationDate=publicationField)
            class StoreContext:
                def __init__(self, vm): self.listVM = vm
            class Dialog:
                def __init__(self, vm): self._storeVM = StoreContext(vm)
                def Bind(self, _event, handler): self.destroyHandler = handler
                def onColumnFilterChange(self, _event):
                    self.nativeCalled = True
                    self._storeVM.listVM.setSortField("native")
            dialogModule = types.ModuleType("gui.addonStoreGui.controls.storeDialog")
            dialogModule.AddonStoreDialog = Dialog
            wx = types.ModuleType("wx")
            wx.EVT_WINDOW_DESTROY = object()
            modelModule = types.ModuleType("addonStore.models.addon")
            modelModule._AddonGUIModel = type("Base", (), {"asdict": lambda self: {}})
            modelModule._AddonStoreModel = type("StoreModel", (), {"publicationDate": property(lambda self: None)})
            modelModule._createStoreModelFromData = lambda _data: Model()
            modelModule._createInstalledStoreModelFromData = lambda _data: Model()
            storeModule = types.ModuleType("gui.addonStoreGui.viewModels.store")
            storeModule.AddonStoreVM = type("Store", (), {"_makeActionsList": lambda self: []})
            modules = {
                "addonStore.models.addon": modelModule, "gui.addonStoreGui.viewModels.addonList": listModule,
                "gui.addonStoreGui.controls.storeDialog": dialogModule,
                "gui.addonStoreGui.viewModels.store": storeModule, "wx": wx,
            }
            class Plugin:
                def _rememberPatch(self, owner, name, replacement): setattr(owner, name, replacement)
            old = {name: sys.modules.get(name) for name in modules}
            try:
                sys.modules.update(modules)
                feature = changelogs.ChangelogFeature(Plugin())
                feature.enable()
                vm = List()
                dialog = Dialog(vm)
                self.assertIs(feature._dialogs[dialog._storeVM](), dialog)
                firstAdded = len(nativeChoices)
                dialog.onColumnFilterChange(types.SimpleNamespace(GetSelection=lambda: firstAdded))
                self.assertFalse(vm._serrebiDateSort)
                self.assertEqual(["old", "publicationUnknown", "new", "updatedUnknown"], vm._addonsFilteredOrdered)
                dialog.onColumnFilterChange(types.SimpleNamespace(GetSelection=lambda: firstAdded + 1))
                self.assertTrue(vm._serrebiDateSort)
                self.assertEqual(["new", "publicationUnknown", "old", "updatedUnknown"], vm._addonsFilteredOrdered)
                # First published sorts by the proven first-publication time,
                # unknown dates last, and clears the Last updated sort.
                dialog.onColumnFilterChange(types.SimpleNamespace(GetSelection=lambda: firstAdded + 2))
                self.assertFalse(vm._serrebiFirstPublishedSort)
                self.assertIsNone(vm._serrebiDateSort)
                self.assertEqual(["old", "new", "updatedUnknown", "publicationUnknown"], vm._addonsFilteredOrdered)
                dialog.onColumnFilterChange(types.SimpleNamespace(GetSelection=lambda: firstAdded + 3))
                self.assertTrue(vm._serrebiFirstPublishedSort)
                self.assertEqual(["updatedUnknown", "new", "old", "publicationUnknown"], vm._addonsFilteredOrdered)
                vm._addons["old"].model._serrebiAssetDownloadCount = 0
                vm._addons["new"].model._serrebiAssetDownloadCount = 80
                dialog.onColumnFilterChange(types.SimpleNamespace(GetSelection=lambda: firstAdded + 4))
                self.assertEqual(["old", "new", "publicationUnknown", "updatedUnknown"], vm._addonsFilteredOrdered)
                dialog.onColumnFilterChange(types.SimpleNamespace(GetSelection=lambda: firstAdded + 5))
                self.assertEqual(["new", "old", "publicationUnknown", "updatedUnknown"], vm._addonsFilteredOrdered)
                # A source filter can narrow results without reintroducing native order.
                vm.allowed = ["old", "updatedUnknown"]
                dialog.onColumnFilterChange(types.SimpleNamespace(GetSelection=lambda: firstAdded))
                self.assertEqual(["old", "updatedUnknown"], vm._addonsFilteredOrdered)
                dialog.onColumnFilterChange(types.SimpleNamespace(GetSelection=lambda: 0))
                self.assertIsNone(vm._serrebiDateSort)
                self.assertTrue(dialog.nativeCalled)
                vm._sortByModelField = types.SimpleNamespace(name="publicationDate")
                vm._reverseSort = False
                vm.allowed = ["updatedUnknown", "publicationUnknown", "old", "new"]
                vm._updateAddonListing()
                self.assertEqual(["old", "publicationUnknown", "new", "updatedUnknown"], vm._addonsFilteredOrdered)
                vm._reverseSort = True
                vm._updateAddonListing()
                self.assertEqual(["new", "publicationUnknown", "old", "updatedUnknown"], vm._addonsFilteredOrdered)
                event = types.SimpleNamespace(GetEventObject=lambda: dialog, Skip=lambda: None)
                dialog.destroyHandler(event)
                self.assertFalse(dialog._serrebiChangelogAlive)
                self.assertNotIn(dialog._storeVM, feature._dialogs)
            finally:
                for name, value in old.items():
                    if value is None: sys.modules.pop(name, None)
                    else: sys.modules[name] = value

    def test_factory_and_cache_round_trip_keep_extension_metadata(self):
        class Base:
            def asdict(self):
                return {"addonId": "example"}
        class Model(Base):
            pass
        modelModule = types.ModuleType("addonStore.models.addon")
        modelModule._AddonGUIModel = Base
        modelModule._AddonStoreModel = type("StoreModel", (), {"publicationDate": property(lambda self: None)})
        modelModule._createStoreModelFromData = lambda _data: Model()
        modelModule._createInstalledStoreModelFromData = lambda _data: Model()
        dataManager = types.ModuleType("addonStore.dataManager")
        dataManager._createStoreModelFromData = modelModule._createStoreModelFromData
        dataManager._createInstalledStoreModelFromData = modelModule._createInstalledStoreModelFromData
        listModule = types.ModuleType("gui.addonStoreGui.viewModels.addonList")
        publicationField = types.SimpleNamespace(name="publicationDate", displayString="Publication date")
        listModule.AddonListField = types.SimpleNamespace(publicationDate=publicationField)
        listModule.AddonListVM = type(
            "List",
            (),
            {
                "_getFilteredSortedIds": lambda self: [],
                "setSortField": lambda self, *_args, **_kwargs: None,
                "_getAddonFieldText": lambda self, item, field: "",
                "_columnSortChoices": property(lambda self: ["Name (ascending)"]),
            },
        )
        storeModule = types.ModuleType("gui.addonStoreGui.viewModels.store")
        storeModule.AddonStoreVM = type("Store", (), {"_makeActionsList": lambda self: []})
        dialogModule = types.ModuleType("gui.addonStoreGui.controls.storeDialog")
        dialogModule.AddonStoreDialog = type(
            "Dialog",
            (),
            {"__init__": lambda self, *_args, **_kwargs: None, "onColumnFilterChange": lambda self, evt: None},
        )
        wx = types.ModuleType("wx")
        wx.EVT_WINDOW_DESTROY = object()
        modules = {
            "addonStore.models.addon": modelModule, "addonStore.dataManager": dataManager,
            "gui.addonStoreGui.viewModels.addonList": listModule,
            "gui.addonStoreGui.viewModels.store": storeModule,
            "gui.addonStoreGui.controls.storeDialog": dialogModule,
            "wx": wx,
        }
        class Plugin:
            def __init__(self): self.patches = []
            def _rememberPatch(self, owner, name, replacement):
                original = getattr(owner, name)
                setattr(owner, name, replacement)
                self.patches.append((owner, name, original, replacement))
        plugin = Plugin()
        old = dict((name, sys.modules.get(name)) for name in modules)
        try:
            sys.modules.update(modules)
            changelogs.ChangelogFeature(plugin).enable()
            model = modelModule._createStoreModelFromData(
                {
                    "changelog": "Notes", "releaseTime": 123, "lastUpdatedTime": 789,
                    "originalPublicationTime": 111,
                    "assetDownloadCount": 0,
                    "originalPublicationSource": "https://evidence.example/initial",
                },
            )
            self.assertEqual(123, model.asdict()["releaseTime"])
            self.assertEqual(789, model.asdict()["lastUpdatedTime"])
            self.assertEqual(111, model.asdict()["originalPublicationTime"])
            self.assertEqual(0, model.asdict()["assetDownloadCount"])
            self.assertEqual(
                "https://evidence.example/initial", model.asdict()["originalPublicationSource"],
            )
            cached = dataManager._createInstalledStoreModelFromData(
                {"changelog": "Cached", "releaseTime": 456, "lastUpdatedTime": 987},
            )
            self.assertEqual(987, cached.asdict()["lastUpdatedTime"])
        finally:
            for name, value in old.items():
                if value is None: sys.modules.pop(name, None)
                else: sys.modules[name] = value
