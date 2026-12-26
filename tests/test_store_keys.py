"""Add-on list keys: detail keys, arrow tab switching and the F-keys."""
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest import mock

FOLDER = Path(__file__).resolve().parents[1] / "helper" / "globalPlugins"


class Event:
    def __init__(self, key, modifiers=0, raw=None):
        self.key, self.modifiers, self.raw = key, modifiers, key if raw is None else raw
        self.skipped = False

    def GetKeyCode(self): return self.key
    def GetModifiers(self): return self.modifiers
    def GetRawKeyCode(self): return self.raw
    def Skip(self): self.skipped = True


class Book:
    def __init__(self, names):
        self.names, self.index, self.focused = names, 0, False
    def GetPageCount(self): return len(self.names)
    def GetSelection(self): return self.index
    def GetPageText(self, index): return self.names[index]
    def ChangeSelection(self, index): self.index = index
    def SetFocus(self): self.focused = True


class StoreKeysTests(unittest.TestCase):
    def setUp(self):
        self.config = types.ModuleType("config")
        self.config.conf = {"serrebiStore": {}}
        self.spoken = []
        ui = types.ModuleType("ui")
        ui.message = self.spoken.append
        wx = types.ModuleType("wx")
        wx.MOD_NONE, wx.MOD_ALT, wx.MOD_SHIFT = 0, 1, 4
        wx.MOD_CONTROL, wx.WXK_SPACE, wx.WXK_ESCAPE, wx.WXK_TAB = 2, 32, 27, 9
        wx.WXK_UP, wx.WXK_DOWN, wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER = 315, 317, 13, 370
        wx.WXK_LEFT, wx.WXK_RIGHT, wx.WXK_F1, wx.WXK_F2, wx.WXK_F4, wx.WXK_F5, wx.WXK_F7 = (
            314, 316, 340, 341, 343, 344, 346)
        self.focus = None
        wx.Window = types.SimpleNamespace(FindFocus=lambda: self.focus)
        globalVars = types.ModuleType("globalVars")
        globalVars.appArgs = types.SimpleNamespace(secure=False)
        package = types.ModuleType("storeKeysPackage")
        package.__path__ = [str(FOLDER)]
        modules = {"config": self.config, "wx": wx, "ui": ui, "globalVars": globalVars,
                   "storeKeysPackage": package}
        patcher = mock.patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        spec = importlib.util.spec_from_file_location(
            "storeKeysPackage._addonStoreKeys", FOLDER / "_addonStoreKeys.py")
        self.module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = self.module
        spec.loader.exec_module(self.module)
        self.feature = self.module.KeysFeature(plugin=None)

    def dialog(self, tab="AVAILABLE", **model):
        values = dict(displayName="Tool", description="Does things.", addonVersionName="2.0",
                      channel=types.SimpleNamespace(displayString="Stable"), publisher="Pub",
                      minimumNVDAVersion=(2025, 1, 0), lastTestedNVDAVersion=(2026, 3, 0),
                      URL="https://host.invalid/a/tool-2.0.nvda-addon", submissionTime=None)
        values.update(model)
        item = types.SimpleNamespace(model=types.SimpleNamespace(**values),
                                     status=types.SimpleNamespace(displayString="Available"))
        store = types.SimpleNamespace(
            listVM=types.SimpleNamespace(getSelection=lambda: item),
            _filteredStatusKey=types.SimpleNamespace(name=tab))
        dialog = types.SimpleNamespace(_storeVM=store, addonListView=object(),
                                       addonListTabs=Book(["Installed", "Updatable", "Available"]))
        dialog.onListTabPageChange = lambda event: dialog.addonListTabs.SetFocus()
        dialog.addonListView = types.SimpleNamespace(SetFocus=lambda: None)
        self.focus = dialog.addonListView
        return dialog

    def press(self, dialog, key, modifiers=0, raw=None):
        event = Event(key, modifiers, raw)
        self.feature.keyPressed(dialog, event)
        return event

    def test_every_key_is_off_until_its_setting_is_on(self):
        dialog = self.dialog()
        for key, raw in ((ord("1"), 0x31), (316, None), (340, None), (ord("1"), None)):
            self.assertTrue(self.press(dialog, key, raw=raw).skipped)
        self.assertEqual([], self.spoken)

    def test_number_keys_read_one_detail_and_minus_reads_other_details(self):
        self.config.conf["serrebiStore"]["detailKeys"] = True
        dialog = self.dialog(tab="UPDATE", _addonHandlerModel=types.SimpleNamespace(version="1.0"))
        dialog.addonDetailsView = types.SimpleNamespace(
            otherDetailsTextCtrl=types.SimpleNamespace(GetValue=lambda: "ID: tool"))
        for raw in (0x31, 0x34, 0x36, 0x38, 0xBD):
            self.assertFalse(self.press(dialog, raw, raw=raw).skipped)
        self.assertEqual(self.spoken, [
            "Name. Tool", "Installed version. 1.0, Available version 2.0", "Publisher. Pub",
            "Install date. none", "Other details. ID: tool",
        ])
        self.assertTrue(self.press(dialog, ord("1"), modifiers=2, raw=0x31).skipped)

    def test_arrows_switch_tabs_and_stay_in_the_list(self):
        self.config.conf["serrebiStore"]["arrowTabs"] = True
        dialog = self.dialog()
        book = dialog.addonListTabs
        self.press(dialog, 314)
        self.assertEqual((book.index, self.spoken[-1]), (0, "Already at the first tab"))
        self.press(dialog, 316)
        self.assertEqual((book.index, self.spoken[-1], book.focused), (1, "Updatable", False))
        book.index = 2
        self.press(dialog, 316)
        self.assertEqual(self.spoken[-1], "Already at the last tab")
        self.config.conf["serrebiStore"]["wrapTabs"] = True
        self.press(dialog, 316)
        self.assertEqual((book.index, self.spoken[-1]), (0, "Installed"))

    def test_column_review_reads_cells_in_visual_order_without_changing_selection(self):
        self.config.conf["serrebiStore"]["arrowTabs"] = True
        dialog = self.dialog()
        columns = ("Name", "Version", "Publisher")
        rows = (("Tool", "2.0", "Publisher A"), ("Other", "1.0", "Publisher B"))
        control = dialog.addonListView
        control.GetFocusedItem = lambda: 0
        control.GetItemCount = lambda: len(rows)
        control.GetColumnCount = lambda: len(columns)
        control.GetColumnsOrder = lambda: [0, 2, 1]
        control.GetColumn = lambda col: types.SimpleNamespace(GetText=lambda: columns[col])
        control.OnGetItemText = lambda row, col: rows[row][col]
        control.EnsureVisible = mock.Mock()
        self.assertFalse(self.press(dialog, 32, modifiers=6).skipped)
        self.press(dialog, 316)
        self.press(dialog, 317)
        self.assertEqual(["Name. Tool", "Publisher. Publisher A", "Publisher B"],
                         [text for text in self.spoken if text != "Column review on"])
        control.EnsureVisible.assert_called_once_with(1)
        self.assertFalse(self.press(dialog, 13).skipped)
        self.assertEqual(0, dialog.addonListTabs.index)
        self.assertFalse(self.press(dialog, 27).skipped)
        self.press(dialog, 316)
        self.assertEqual(1, dialog.addonListTabs.index)

    def test_function_keys_copy_on_a_double_press(self):
        self.config.conf["serrebiStore"]["functionKeys"] = True
        dialog = self.dialog()
        copied = []
        with mock.patch.object(self.module, "_copy", copied.append):
            self.press(dialog, 340)
            self.press(dialog, 340)
            self.press(dialog, 340, modifiers=4)
        self.assertEqual(self.spoken, ["Does things.", "No changes are listed for this version."])
        self.assertEqual(copied, ["Does things."])

    def test_a_quick_repeat_counts_and_a_slow_one_starts_again(self):
        with mock.patch.object(self.module.time, "monotonic", side_effect=[0, 0.3, 0.6, 2.0]):
            self.assertEqual([self.feature.presses("F5") for _ in range(4)], [1, 2, 3, 1])

    def copyDialog(self, sortField="displayName", selected=(0, 1)):
        def item(name, count, updated):
            return types.SimpleNamespace(
                model=types.SimpleNamespace(
                    displayName=name, addonVersionName="2.0", addonId=name.casefold(),
                    description="Does things.", publisher="Pub",
                    channel=types.SimpleNamespace(displayString="Stable"),
                    URL="https://host.invalid/%s.nvda-addon" % name.casefold(),
                    submissionTime=updated, _serrebiAssetDownloadCount=count),
                status=types.SimpleNamespace(displayString="Available"))
        items = [item("Tool", 1234, 1700000000000), item("Other", 5, 1600000000000)]
        vm = types.SimpleNamespace(
            getSelection=lambda: items[0], getAddonAtIndex=lambda index: items[index],
            _sortByModelField=types.SimpleNamespace(name=sortField), _reverseSort=True)
        if sortField == "downloadCount":
            vm._serrebiDownloadSort = True
        elif sortField == "lastUpdated":
            vm._serrebiDateSort = True
        elif sortField == "firstPublished":
            vm._serrebiFirstPublishedSort = True
        rows = list(selected)
        control = types.SimpleNamespace(
            SetFocus=lambda: None,
            GetFirstSelected=lambda: rows[0] if rows else -1,
            GetNextSelected=lambda index: rows[rows.index(index) + 1]
            if index in rows and rows.index(index) + 1 < len(rows) else -1)
        dialog = types.SimpleNamespace(
            _storeVM=types.SimpleNamespace(listVM=vm), addonListView=control)
        self.focus = control
        return dialog

    def test_ctrl_shift_c_copies_name_and_the_download_sort_value_for_each_selected_row(self):
        copied = []
        with mock.patch.object(self.module, "_copy", copied.append):
            event = self.press(self.copyDialog("downloadCount"), ord("C"), modifiers=6)
        self.assertFalse(event.skipped)
        self.assertEqual(copied, [
            "Tool\tRelease file downloads: 1234\nOther\tRelease file downloads: 5"])

    def test_copy_follows_the_date_sort_and_never_repeats_a_checked_sort_field(self):
        self.config.conf["serrebiStore"]["copyFields"] = ["downloadLink", "lastUpdated", "version"]
        text = self.module.copyText(self.copyDialog("lastUpdated", selected=(0,)))
        parts = text.split("\t")
        self.assertEqual(parts[0], "Tool")
        self.assertTrue(parts[1].startswith("Last updated: "))
        self.assertEqual(parts[2], "Version: 2.0")
        self.assertEqual(parts[3], "Download link: https://host.invalid/tool.nvda-addon")
        self.assertEqual(len(parts), 4)

    def test_copy_sorted_by_name_is_name_only_plus_checked_extras(self):
        self.assertEqual(self.module.copyText(self.copyDialog("displayName", selected=(1,))), "Other")
        self.config.conf["serrebiStore"]["copyFields"] = ["bogus", "addonId", "addonId"]
        self.assertEqual(self.module.copyFieldKeys(), ["addonId"])
        self.assertEqual(
            self.module.copyText(self.copyDialog("displayName", selected=(1,))),
            "Other\tAdd-on ID: other")

    def test_copy_relevance_sort_uses_the_search_rank_and_first_published_uses_iso_date(self):
        dialog = self.copyDialog("searchRank", selected=(0,))
        dialog._storeVM.listVM.getAddonAtIndex(0).searchRank = lambda term: 3
        dialog._storeVM.listVM._filterString = "tool"
        self.assertEqual(self.module.copyText(dialog), "Tool\tRelevance: 3")
        dialog = self.copyDialog("firstPublished", selected=(0,))
        dialog._storeVM.listVM.getAddonAtIndex(0).model._serrebiOriginalPublicationTime = 1700000000000
        self.assertTrue(self.module.copyText(dialog).startswith("Tool\tFirst published: 2023-11-1"))

    def test_copy_with_no_selection_says_so_and_copies_nothing(self):
        dialog = self.copyDialog("displayName", selected=())
        dialog._storeVM.listVM.getSelection = lambda: None
        copied = []
        with mock.patch.object(self.module, "_copy", copied.append):
            self.feature.copySelection(dialog)
        self.assertEqual(copied, [])
        self.assertEqual(self.spoken, ["No add-on selected"])

    def test_download_names_never_leave_the_folder(self):
        model = types.SimpleNamespace(URL="https://h.invalid/x/My%20Tool-1.0.nvda-addon",
                                      addonId="tool", addonVersionName="1.0")
        self.assertEqual(self.module.downloadName(model), "My Tool-1.0.nvda-addon")
        model.URL = "https://h.invalid/download?id=5"
        self.assertEqual(self.module.downloadName(model), "tool-1.0.nvda-addon")
        model.URL, model.addonId = "https://h.invalid/x/..%2F..%2Fevil.nvda-addon", "x"
        self.assertNotIn("/", self.module.downloadName(model))
        model.URL = "file:///C:/evil.nvda-addon"
        self.assertEqual(self.module.downloadName(model), "x-1.0.nvda-addon")

    def test_a_download_cut_off_halfway_is_not_called_downloaded(self):
        import io
        import os
        import sys
        import tempfile

        class Response(io.BytesIO):
            length = 4

        spoken = []
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.dict(sys.modules, {"ui": types.SimpleNamespace(message=spoken.append)}), \
                mock.patch.object(self.module, "downloadFolder", lambda: folder), \
                mock.patch.object(self.module, "urlopen", lambda *a, **k: Response(b"half")), \
                mock.patch.object(self.module.wx, "CallAfter", lambda f, *a: f(*a), create=True), \
                mock.patch.object(self.module.threading, "Thread", lambda target, **k: types.SimpleNamespace(start=target)):
            self.module.downloadFile("https://h.invalid/a.nvda-addon", "a.nvda-addon")
            self.assertEqual(spoken[-1], "Could not download a.nvda-addon")
            self.assertEqual(os.listdir(folder), [])


if __name__ == "__main__":
    unittest.main()
