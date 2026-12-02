import builtins
from enum import Enum
import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
import weakref
from unittest import mock


PATH = Path(__file__).resolve().parents[1] / "helper/globalPlugins/_addonStoreBrowsing.py"


class BrowsingTests(unittest.TestCase):
    def setUp(self):
        wx = types.ModuleType("wx")
        wx.Dialog = object
        wx.StaticText = type("StaticText", (), {})
        wx.CallAfter = lambda callback, *args: callback(*args)
        wx.EVT_BUTTON = object()
        wx.EVT_CHAR_HOOK = object()
        wx.WXK_TAB = 9
        wx.EVT_UPDATE_UI = object()
        wx.ID_CLOSE = 1000
        wx.LEFT = 1
        class Button:
            def __init__(self, parent, label):
                self.label = label
                self.handler = None
                self.handlers = {}

            def Bind(self, event, handler):
                self.handler = handler
                self.handlers[event] = handler

            def Disable(self):
                pass

        wx.Button = Button

        class CheckBox(Button):
            value = False

            def SetValue(self, value):
                self.value = value

            def IsChecked(self):
                return self.value

            def MoveAfterInTabOrder(self, other):
                self.after = other

        wx.CheckBox = CheckBox
        wx.EVT_CHECKBOX = object()
        wx.EVT_KILL_FOCUS = object()
        wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER = 13, 370
        wx.HORIZONTAL = 4
        wx.BoxSizer = mock.Mock()

        class TextCtrl:
            def __init__(self, parent, label=""):
                self.label, self.text, self.handlers = label, "", {}

            def Bind(self, event, handler):
                self.handlers[event] = handler

            def GetValue(self):
                return self.text

            def ChangeValue(self, text):
                self.text = text

            def Show(self, show):
                self.shown = show

        wx.TextCtrl = wx.StaticText = TextCtrl
        wx.ALIGN_CENTER_VERTICAL = 2
        wx.TOP = 4
        handler = types.ModuleType("addonHandler")
        handler.initTranslation = lambda: None
        config = types.ModuleType("config")
        config.conf = {"serrebiStore": {}}
        self.config = config
        spec = importlib.util.spec_from_file_location("browsing_test", PATH)
        self.module = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, {"wx": wx, "addonHandler": handler, "config": config}), \
                mock.patch.object(builtins, "_", lambda text: text, create=True):
            spec.loader.exec_module(self.module)

    def test_column_order_hidden_fields_and_name_requirement(self):
        fields = [types.SimpleNamespace(name=name) for name in ("displayName", "status", "publisher")]
        order = ["source", "status", "source", "obsolete"]
        layout = self.module._layoutFields(fields, order,
                                            self.module._hiddenColumns(order, ["publisher", "displayName"]))
        self.assertEqual(["source", "status", "displayName"],
                         [field if isinstance(field, str) else field.name for field in layout])
        self.assertEqual(["displayName", "status", "publisher"], [field.name for field in fields])

    def test_first_published_column_is_opt_in_until_a_saved_layout_lists_it(self):
        fields = [types.SimpleNamespace(name="displayName")]
        names = lambda order, hidden: [field if isinstance(field, str) else field.name
            for field in self.module._layoutFields(fields, order, self.module._hiddenColumns(order, hidden))]
        # Fresh install and a layout saved before the column existed: not spoken.
        self.assertNotIn("firstPublished", names([], []))
        self.assertNotIn("firstPublished", names(["displayName", "source"], []))
        # Saved unchecked stays hidden; saved checked is shown in its place.
        self.assertNotIn("firstPublished", names(["firstPublished", "displayName"], ["firstPublished"]))
        self.assertEqual(["firstPublished", "displayName", "source"],
                         names(["firstPublished", "displayName"], []))

    def test_invalid_and_future_state_are_ignored(self):
        for text in ("invalid", "[]", '{"version":2,"stores":{"x":{}}}', '{"stores":[]}'):
            self.assertEqual({}, self.module._decodeState(text))
        data = self.module._decodeState('{"version":1,"stores":{"official":{"lastTab":"INSTALLED"}}}')
        self.assertEqual("INSTALLED", data["official"]["lastTab"])

    def test_malformed_settings_fall_back_without_splitting_strings(self):
        self.config.conf["serrebiStore"] = {
            "browseMemory": "broken", "browseAcrossRestarts": "yes",
            "columnOrder": "source,status", "hiddenColumns": ["status", 1, None],
        }
        self.assertEqual("default", self.module._getSetting("browseMemory"))
        self.assertFalse(self.module._getSetting("browseAcrossRestarts"))
        self.assertEqual([], self.module._getSetting("columnOrder"))
        self.assertEqual(["status"], self.module._getSetting("hiddenColumns"))

    def test_include_incompatible_update_checks_only_the_updatable_tab(self):
        class Check:
            def __init__(self):
                self.value = False

            def SetValue(self, value):
                self.value = value

        check = Check()
        store = types.SimpleNamespace(_filterIncludeIncompatible=False,
                                      _filteredStatusKey=types.SimpleNamespace(name="UPDATE"))
        dialog = types.SimpleNamespace(_storeVM=store, includeIncompatibleCtrl=check)
        self.assertFalse(self.module._getSetting("includeIncompatibleUpdate"))
        self.module._forceIncompatibleUpdate(dialog)
        self.assertFalse(store._filterIncludeIncompatible)
        self.assertFalse(check.value)
        self.config.conf["serrebiStore"]["includeIncompatibleUpdate"] = True
        self.module._forceIncompatibleUpdate(dialog)
        self.assertTrue(store._filterIncludeIncompatible)
        self.assertTrue(check.value)
        # A manual uncheck on the Updatable tab is re-checked by the same guard.
        check.value = False
        store._filterIncludeIncompatible = False
        self.module._forceIncompatibleUpdate(dialog)
        self.assertTrue(store._filterIncludeIncompatible)
        self.assertTrue(check.value)
        # Other tabs are untouched.
        store._filteredStatusKey = types.SimpleNamespace(name="AVAILABLE")
        store._filterIncludeIncompatible = False
        check.value = False
        self.module._forceIncompatibleUpdate(dialog)
        self.assertFalse(store._filterIncludeIncompatible)
        self.assertFalse(check.value)
        self.config.conf["serrebiStore"]["includeIncompatibleUpdate"] = "yes"
        self.assertFalse(self.module._getSetting("includeIncompatibleUpdate"))

    def test_source_identity_unknown_and_unicode(self):
        self.assertEqual(self.module._UNKNOWN_SOURCE, self.module._sourceKey(types.SimpleNamespace()))
        model = types.SimpleNamespace(_serrebiStoreSource=" Éditions 中文 ")
        self.assertEqual("éditions 中文", self.module._sourceKey(model))

    def test_snapshot_uses_names_and_stable_id_not_row_number(self):
        vm = types.SimpleNamespace(
            _sortByModelField=types.SimpleNamespace(name="publicationDate"), _reverseSort=True,
            _filterString="தமிழ்", _serrebiSearchScope="title", _serrebiSources={"russian", "github"},
            selectedAddonId="someAddon-stable", _serrebiDateSort=True,
        )
        store = types.SimpleNamespace(listVM=vm, _filterChannelKey=types.SimpleNamespace(name="STABLE"),
                                      _filterEnabledDisabled=types.SimpleNamespace(name="ALL"),
                                      _filterIncludeIncompatible=False)
        state = self.module._snapshot(types.SimpleNamespace(_storeVM=store))
        self.assertEqual("publicationDate", state["sort"])
        self.assertEqual("someAddon-stable", state["selected"])
        self.assertEqual(["github", "russian"], state["sources"])
        self.assertEqual("தமிழ்", state["search"])
        for dateSort in (None, False, True):
            vm._serrebiDateSort = dateSort
            self.assertIs(dateSort, self.module._snapshot(types.SimpleNamespace(_storeVM=store))["dateSort"])
        self.assertTrue(state["dateSort"])

    def test_snapshot_keeps_pending_selection_during_loading_reset(self):
        vm = types.SimpleNamespace(
            _sortByModelField=types.SimpleNamespace(name="displayName"), _reverseSort=False,
            _filterString=None, selectedAddonId=None, _serrebiPendingSelection="saved-stable-id",
        )
        store = types.SimpleNamespace(listVM=vm, _filterChannelKey=types.SimpleNamespace(name="ALL"),
                                      _filterEnabledDisabled=types.SimpleNamespace(name="ALL"),
                                      _filterIncludeIncompatible=False)
        self.assertEqual("saved-stable-id", self.module._snapshot(types.SimpleNamespace(_storeVM=store))["selected"])

    def test_secure_and_unknown_context_fail_closed(self):
        globalVars = types.ModuleType("globalVars")
        globalVars.appArgs = types.SimpleNamespace(secure=True)
        with mock.patch.dict(sys.modules, {"globalVars": globalVars}):
            self.assertTrue(self.module._isSecure())
            globalVars.appArgs.secure = False
            self.assertFalse(self.module._isSecure())

    def test_native_sort_fields_remain_available_with_visual_hidden_columns(self):
        vm = types.SimpleNamespace(presentedFields=["name", "date"], sortableFields=["rank", "name", "date"])
        self.assertEqual(["rank", "name", "date"], self.module._sortFields(vm))

    def _makeAdapter(self):
        class Field(Enum):
            displayName = ("Name", 100)
            status = ("Status", 80)

            def __init__(self, displayString, width):
                self.displayString = displayString
                self.width = width

        class Channel(Enum):
            ALL = 1
            STABLE = 2

        class Enabled(Enum):
            ALL = 1

        class Action:
            def __init__(self):
                self.calls = 0

            def notify(self):
                self.calls += 1

        class ListVM:
            presentedFields = [Field.displayName, Field.status]
            sortableFields = presentedFields

            def resetListItems(self, items):
                self._addonsFilteredOrdered = list(items)

            def setSelection(self, index):
                self.selectedAddonId = None if index is None else self._addonsFilteredOrdered[index]

            def _getFilteredSortedIds(self):
                return list(self._addonsFilteredOrdered)

            def setSortField(self, field, reverse=False):
                self._sortByModelField = field
                self._reverseSort = reverse

            def applyFilter(self, text):
                self._filterString = text or None

        class Dialog:
            def __init__(self, *args, **kwargs):
                pass

            def onClose(self, evt):
                pass

            def onListTabPageChange(self, evt):
                self._storeVM.refresh()

            def _createFilterControls(self, helper):
                pass

            def onColumnFilterChange(self, evt):
                pass

            def onChannelFilterChange(self, evt):
                pass

            def onEnabledFilterChange(self, evt):
                pass

            def onIncompatibleFilterChange(self, evt):
                pass

            def onFilterTextChange(self, evt):
                pass

        class Control:
            def _refreshSelection(self):
                self._addonsListVM.setSelection(None)

            def _refreshColumns(self):
                pass

            def OnGetItemText(self, row, col):
                return f"native-{row}-{col}"

            def OnColClick(self, evt):
                pass

        class Settings:
            def makeSettings(self, sizer):
                pass

            def onSave(self):
                pass

        class Plugin:
            def __init__(self):
                self._sourceSupportPatches = []

            def _rememberPatch(self, owner, name, replacement):
                original = getattr(owner, name)
                setattr(owner, name, replacement)
                self._sourceSupportPatches.append((owner, name, original, replacement))

            def terminate(self):
                pass

        modules = {
            "gui.addonStoreGui.controls.storeDialog": types.SimpleNamespace(AddonStoreDialog=Dialog),
            "gui.addonStoreGui.viewModels.addonList": types.SimpleNamespace(
                AddonListVM=ListVM, AddonListField=Field,
            ),
            "gui.addonStoreGui.controls.addonList": types.SimpleNamespace(AddonVirtualList=Control),
            "addonStore.models.status": types.SimpleNamespace(EnabledStatus=Enabled, _statusFilters={}),
            "addonStore.models.channel": types.SimpleNamespace(
                Channel=Channel, _channelFilters={Channel.ALL: set(), Channel.STABLE: set()},
            ),
            "globalVars": types.SimpleNamespace(appArgs=types.SimpleNamespace(secure=False)),
            "NVDAState": types.SimpleNamespace(shouldWriteToDisk=lambda: True),
        }
        self.config.conf = {
            "serrebiStore": {"browseMemory": "perTab", "rememberPosition": True},
            "addonStore": {"baseServerURL": "mirror"},
        }
        self.config.conf = type("Conf", (dict,), {})(self.config.conf)
        self.config.conf.spec = {"serrebiStore": {}}
        return modules, Plugin(), Dialog, ListVM, Settings, Field, Channel, Enabled, Action

    def test_adapter_restores_selection_and_user_intervention_cancels_pending(self):
        modules, plugin, _, ListVM, Settings, _, _, _, Action = self._makeAdapter()
        with mock.patch.dict(sys.modules, modules):
            self.module.enable(plugin, Settings)
            vm = ListVM()
            vm._addonsFilteredOrdered = []
            vm._addons = {}
            vm._isLoading = False
            vm.updated = Action()
            vm._serrebiPendingSelection = "saved"
            vm.resetListItems(["first", "saved"])
            self.assertEqual("saved", vm.selectedAddonId)
            # No second full list refresh: it re-announced the restored row.
            self.assertEqual(0, vm.updated.calls)
            vm._serrebiPendingSelection = "saved"
            vm.setSelection(0)
            self.assertIsNone(vm._serrebiPendingSelection)
            self.assertEqual("first", vm.selectedAddonId)

    def test_restored_selection_syncs_only_a_list_that_already_shows_the_rows(self):
        modules, plugin, _, ListVM, Settings, _, _, _, Action = self._makeAdapter()
        with mock.patch.dict(sys.modules, modules):
            self.module.enable(plugin, Settings)
            for count, shown, expected in ((0, -1, 0), (2, 1, 0), (2, 0, 1)):
                vm = ListVM()
                vm._addonsFilteredOrdered = []
                vm._isLoading = False
                vm.updated = Action()
                synced = []
                control = types.SimpleNamespace(
                    GetItemCount=lambda count=count: count, GetFirstSelected=lambda shown=shown: shown,
                    _refreshSelection=lambda: synced.append(True),
                )
                dialog = types.SimpleNamespace(addonListView=control)
                vm._serrebiBrowsingDialogRef = lambda dialog=dialog: dialog
                vm._serrebiPendingSelection = "saved"
                vm.resetListItems(["first", "saved"])
                # Count 0: the queued native refresh draws the selection itself.
                # Row already shown: nothing to do. Wrong row shown: sync once.
                self.assertEqual("saved", vm.selectedAddonId)
                self.assertEqual(expected, len(synced), (count, shown))
                self.assertEqual(0, vm.updated.calls)

    def test_core_loading_selection_event_does_not_cancel_saved_selection(self):
        modules, plugin, _, ListVM, Settings, _, _, _, _ = self._makeAdapter()
        with mock.patch.dict(sys.modules, modules):
            self.module.enable(plugin, Settings)
            vm = ListVM()
            vm._addonsFilteredOrdered = []
            vm._serrebiPendingSelection = "saved"
            control = modules["gui.addonStoreGui.controls.addonList"].AddonVirtualList()
            control._addonsListVM = vm
            control._refreshSelection()
            self.assertEqual("saved", vm._serrebiPendingSelection)
            vm.setSelection(None)
            self.assertIsNone(vm._serrebiPendingSelection)

    def test_filter_change_count_waits_for_the_background_reload(self):
        # Every wrapped handler calls store.refresh(); Available loads in a thread
        # that sets _isLoading only once it runs. Speaking at once said "No add-ons".
        modules, plugin, Dialog, ListVM, Settings, Field, Channel, Enabled, Action = self._makeAdapter()
        calls = []
        shared = types.ModuleType("fakepkg._addonStoreCustomization")
        shared.announceCount = lambda store, reloads=False: calls.append((store, reloads))
        globalVars = types.ModuleType("globalVars")
        globalVars.appArgs = types.SimpleNamespace(secure=False)
        modules = {**modules, "globalVars": globalVars, "fakepkg": types.ModuleType("fakepkg"),
            "fakepkg._addonStoreCustomization": shared}
        # Resolve the module's relative import against the stub package.
        self.module.__package__, self.module.__spec__ = "fakepkg", None
        with mock.patch.dict(sys.modules, modules):
            self.module.enable(plugin, Settings)
            vm = ListVM()
            vm._addonsFilteredOrdered = []
            vm._addons = {}
            vm.updated = Action()
            vm._sortByModelField = Field.displayName
            vm._reverseSort = False
            vm._filterString = None
            vm._serrebiSources = None
            vm.selectedAddonId = None
            vm._isLoading = False
            store = types.SimpleNamespace(
                listVM=vm, _filteredStatusKey=types.SimpleNamespace(name="AVAILABLE"),
                _filterChannelKey=Channel.STABLE, _filterEnabledDisabled=Enabled.ALL,
                _filterIncludeIncompatible=False,
            )
            dialog = object.__new__(Dialog)
            dialog._storeVM = store
            dialog._serrebiCurrentTab = "AVAILABLE"
            dialog.onChannelFilterChange(None)
        self.assertEqual([(store, True)], calls)

    def test_adapter_persists_session_state_when_restart_memory_is_enabled_later(self):
        modules, plugin, Dialog, ListVM, Settings, Field, Channel, Enabled, Action = self._makeAdapter()
        with mock.patch.dict(sys.modules, modules):
            self.module.enable(plugin, Settings)
            vm = ListVM()
            vm._addonsFilteredOrdered = ["saved"]
            vm._addons = {}
            vm.updated = Action()
            vm._sortByModelField = Field.displayName
            vm._reverseSort = False
            vm._filterString = None
            vm._serrebiSources = None
            vm.selectedAddonId = "saved"
            store = types.SimpleNamespace(
                listVM=vm, _filteredStatusKey=types.SimpleNamespace(name="AVAILABLE"),
                _filterChannelKey=Channel.STABLE, _filterEnabledDisabled=Enabled.ALL,
                _filterIncludeIncompatible=False,
            )
            dialog = object.__new__(Dialog)
            dialog._storeVM = store
            dialog._serrebiCurrentTab = "AVAILABLE"
            dialog.onChannelFilterChange(None)
            self.assertNotIn("browseState", self.config.conf["serrebiStore"])

            self.config.conf["serrebiStore"]["browseAcrossRestarts"] = True
            panel = Settings()
            panel._browseMode = types.SimpleNamespace(GetSelection=lambda: 2)
            panel._browseChecks = {
                "browseAcrossRestarts": types.SimpleNamespace(IsChecked=lambda: True),
                "rememberTab": types.SimpleNamespace(IsChecked=lambda: False),
                "rememberPosition": types.SimpleNamespace(IsChecked=lambda: True),
            }
            panel._columnNames = ["displayName", "status"]
            panel._columnsList = types.SimpleNamespace(IsChecked=lambda index: True)
            panel.onSave()
            state = json.loads(self.config.conf["serrebiStore"]["browseState"])
            self.assertEqual("saved", state["stores"]["mirror"]["tabs"]["AVAILABLE"]["selected"])

    def test_dialog_callbacks_do_not_keep_destroyed_store_alive(self):
        modules, plugin, Dialog, ListVM, Settings, Field, Channel, Enabled, Action = self._makeAdapter()
        with mock.patch.dict(sys.modules, modules):
            self.module.enable(plugin, Settings)
            vm = ListVM()
            vm._addonsFilteredOrdered = []
            vm._addons = {}
            vm.updated = Action()
            vm._sortByModelField = Field.displayName
            vm._reverseSort = False
            vm._filterString = None
            vm._serrebiSources = None
            vm.selectedAddonId = None
            store = types.SimpleNamespace(
                listVM=vm, _filteredStatusKey=types.SimpleNamespace(name="AVAILABLE"),
                _filterChannelKey=Channel.STABLE, _filterEnabledDisabled=Enabled.ALL,
                _filterIncludeIncompatible=False,
            )
            dialog = object.__new__(Dialog)
            dialog._storeVM = store
            Dialog.__init__(dialog)
            callback = dialog._serrebiSaveBrowsing
            dialogRef = weakref.ref(dialog)
            del dialog
            self.assertIsNone(dialogRef())
            # A feature layered outside browsing may retain this callback.
            # It still cannot retain the destroyed dialog.
            callback()

    def test_keyboard_traversal_and_source_filter_dialog_lifetime(self):
        modules, plugin, Dialog, ListVM, Settings, Field, Channel, Enabled, Action = self._makeAdapter()
        with mock.patch.dict(sys.modules, modules):
            self.module.enable(plugin, Settings)
            vm = ListVM()
            vm._addonsFilteredOrdered = []
            vm._addons = {}
            vm.updated = Action()
            vm._sortByModelField = Field.displayName
            vm._reverseSort = False
            vm._filterString = None
            vm._serrebiSources = None
            vm.selectedAddonId = None
            store = types.SimpleNamespace(
                listVM=vm, _filteredStatusKey=types.SimpleNamespace(name="AVAILABLE"),
                _filterChannelKey=Channel.STABLE, _filterEnabledDisabled=Enabled.ALL,
                _filterIncludeIncompatible=False,
            )
            dialog = object.__new__(Dialog)
            dialog._storeVM = store
            external = mock.Mock()
            footer = external.GetContainingSizer.return_value
            dialog.externalInstallButton = external
            dialog.addonListTabs = mock.Mock()
            dialog.searchFilterCtrl = mock.Mock()
            dialog._serrebiSearchScopeCtrl = mock.Mock()
            dialog.addonListView = mock.Mock()
            details = dialog.addonDetailsView = mock.Mock()
            for name in ("columnFilterCtrl", "channelFilterCtrl",
                         "includeIncompatibleCtrl", "enabledFilterCtrl"):
                setattr(dialog, name, mock.Mock())
            line = dialog.includeIncompatibleCtrl.GetContainingSizer.return_value
            filters = mock.Mock()
            filters.GetChildren.return_value = [types.SimpleNamespace(GetSizer=lambda: line)]
            root = mock.Mock()
            root.GetChildren.return_value = [
                types.SimpleNamespace(GetSizer=lambda: None),
                types.SimpleNamespace(GetSizer=lambda: filters),
            ]
            dialog.GetSizer = lambda: root
            closeButton = mock.Mock()
            dialog.FindWindowById = mock.Mock(return_value=closeButton)
            dialog.Layout = mock.Mock()
            dialog.Bind = mock.Mock()
            plugin._storeWebsite = lambda key: "https://example.invalid"
            with mock.patch.object(builtins, "_", lambda text: text, create=True):
                Dialog.__init__(dialog)
            source, web = [call.args[0] for call in footer.Add.call_args_list]
            exclude = dialog._serrebiExcludeUnknownCtrl
            self.assertEqual("E&xclude add-ons with unknown sort value", exclude.label)
            # Its own row under the filter line, never inside it: a wider line
            # squeezes the details pane beside the list.
            self.assertEqual((1, exclude), filters.Insert.call_args_list[0].args)
            # Then, in order, each date checkbox with a row for each of its fields.
            self.assertEqual([2, 3, 4, 5, 6, 7], [call.args[0] for call in filters.Insert.call_args_list[1:]])
            dates = [control for controls in dialog._serrebiDateCtrls.values() for control in controls]
            self.assertEqual(6, len(dates))
            for box, *fields in dialog._serrebiDateCtrls.values():
                self.assertFalse(box.IsChecked())
                self.assertEqual([False, False], [field.shown for field in fields])
            line.Insert.assert_not_called()
            self.assertIs(dialog.enabledFilterCtrl, exclude.after)
            self.assertEqual("Filter so&urces and downloads...", source.label)
            self.assertEqual("View store on &web", web.label)
            settings = mock.Mock()
            footer.GetChildren.return_value = [
                types.SimpleNamespace(GetWindow=lambda button=button: button)
                for button in (external, source, web, settings)
            ]
            order = [
                dialog.addonListTabs, dialog.columnFilterCtrl, dialog.channelFilterCtrl,
                dialog.includeIncompatibleCtrl, dialog.enabledFilterCtrl, exclude, *dates,
                dialog.searchFilterCtrl, dialog._serrebiSearchScopeCtrl,
                dialog.addonListView, details.descriptionTextCtrl, details.actionsButton,
                details.otherDetailsTextCtrl, external,
                source, web, settings, closeButton,
            ]
            focus = dialog.addonListTabs
            self.module.wx.Window = types.SimpleNamespace(FindFocus=lambda: focus)
            def setFocus(control):
                nonlocal focus
                focus = control
            for control in order:
                control.IsShownOnScreen = lambda: True
                control.IsEnabled = lambda: True
                control.SetFocusFromKbd = lambda control=control: setFocus(control)
            handlers = [call.args[1] for call in dialog.Bind.call_args_list
                        if call.args[0] is self.module.wx.EVT_CHAR_HOOK]
            self.assertEqual(1, len(handlers))
            onKey = handlers[0]
            evt = mock.Mock()
            evt.GetKeyCode.return_value = self.module.wx.WXK_TAB
            evt.ControlDown.return_value = evt.AltDown.return_value = evt.MetaDown.return_value = False
            for reverse in (False, True):
                evt.ShiftDown.return_value = reverse
                expected = list(reversed(order[1:])) if reverse else order[1:]
                for control in [*expected, order[0]]:
                    onKey(evt)
                    self.assertIs(control, focus)
            evt.Skip.assert_not_called()

            # A tab can hide filters or the details panel. Disabled controls
            # also drop out in both directions without changing the sequence.
            details.descriptionTextCtrl.IsShownOnScreen = lambda: False
            details.actionsButton.IsEnabled = lambda: False
            details.otherDetailsTextCtrl.IsShownOnScreen = lambda: False
            dialog.includeIncompatibleCtrl.IsShownOnScreen = lambda: False
            focus = dialog.addonListView
            evt.ShiftDown.return_value = False
            onKey(evt)
            self.assertIs(external, focus)
            evt.ShiftDown.return_value = True
            onKey(evt)
            self.assertIs(dialog.addonListView, focus)
            evt.ControlDown.return_value = True
            onKey(evt)
            evt.Skip.assert_called_once_with()
            self.assertIs(dialog.addonListView, focus)
            del focus, order
            dialogRef = weakref.ref(dialog)
            handler = source.handler
            del dialog
            self.assertIsNone(dialogRef())
            handler(None)

    def test_user_selection_is_saved_without_waiting_for_a_tab_change(self):
        modules, plugin, Dialog, ListVM, Settings, Field, Channel, Enabled, Action = self._makeAdapter()
        self.config.conf["serrebiStore"]["browseAcrossRestarts"] = True
        with mock.patch.dict(sys.modules, modules):
            self.module.enable(plugin, Settings)
            vm = ListVM()
            vm._addonsFilteredOrdered = ["first", "saved"]
            vm._addons = {}
            vm.updated = Action()
            vm._sortByModelField = Field.displayName
            vm._reverseSort = False
            vm._filterString = None
            vm._serrebiSources = None
            vm.selectedAddonId = None
            store = types.SimpleNamespace(
                listVM=vm, _filteredStatusKey=types.SimpleNamespace(name="AVAILABLE"),
                _filterChannelKey=Channel.STABLE, _filterEnabledDisabled=Enabled.ALL,
                _filterIncludeIncompatible=False,
            )
            dialog = object.__new__(Dialog)
            dialog._storeVM = store
            Dialog.__init__(dialog)
            vm.setSelection(1)
            state = json.loads(self.config.conf["serrebiStore"]["browseState"])
            self.assertEqual("saved", state["stores"]["mirror"]["tabs"]["AVAILABLE"]["selected"])

    def test_adapter_refreshes_once_after_tab_defaults_and_restore(self):
        modules, plugin, Dialog, ListVM, Settings, Field, Channel, Enabled, Action = self._makeAdapter()
        self.config.conf["serrebiStore"].update({"browseMemory": "default", "rememberPosition": False})
        with mock.patch.dict(sys.modules, modules):
            self.module.enable(plugin, Settings)
            calls = []
            vm = ListVM()
            vm._addonsFilteredOrdered = []
            vm._addons = {}
            vm.updated = Action()
            vm._serrebiSources = None
            store = types.SimpleNamespace(
                listVM=vm, _filteredStatusKey=types.SimpleNamespace(name="AVAILABLE"),
                refresh=lambda: calls.append("refresh"),
            )
            dialog = object.__new__(Dialog)
            dialog._storeVM = store
            dialog.onListTabPageChange(None)
            self.assertEqual(["refresh"], calls)

    def test_sort_the_next_tab_lacks_falls_back_to_name(self):
        # NVDA indexes the current sort in the next tab's fields. Install date is
        # not one of Available's: the ValueError left the old list showing, and
        # the recorded traceback kept the closed Store alive, so it never reopened.
        modules, plugin, Dialog, ListVM, Settings, Field, Channel, Enabled, Action = self._makeAdapter()
        self.config.conf["serrebiStore"].update({"browseMemory": "default", "rememberPosition": False})
        installDate = types.SimpleNamespace(name="installDate", hideStatuses=frozenset({"AVAILABLE"}))

        def nativeTabChange(dialog, evt):
            vm = dialog._storeVM.listVM
            for field in (vm._prevSortByModelField, vm._sortByModelField):
                if dialog._statusFilterKey in getattr(field, "hideStatuses", ()):
                    raise ValueError("%r is not in list" % field)

        Dialog.onListTabPageChange = nativeTabChange
        with mock.patch.dict(sys.modules, modules):
            self.module.enable(plugin, Settings)
            for target, expected in (
                ("AVAILABLE", (Field.displayName, False)), ("INSTALLED", (installDate, True)),
            ):
                vm = ListVM()
                vm._addonsFilteredOrdered = []
                vm._addons = {}
                vm.updated = Action()
                vm._sortByModelField = vm._prevSortByModelField = installDate
                vm._reverseSort = vm._prevReverseSort = True
                dialog = object.__new__(Dialog)
                dialog._statusFilterKey = target
                dialog._storeVM = types.SimpleNamespace(
                    listVM=vm, _filteredStatusKey=types.SimpleNamespace(name=target), refresh=lambda: None,
                )
                dialog.onListTabPageChange(None)
                self.assertEqual(expected, (vm._sortByModelField, vm._reverseSort))
                self.assertEqual(expected, (vm._prevSortByModelField, vm._prevReverseSort))

    def test_tab_change_paints_the_new_selection_into_details_at_once(self):
        modules, plugin, Dialog, ListVM, Settings, Field, Channel, Enabled, Action = self._makeAdapter()
        self.config.conf["serrebiStore"].update({"browseMemory": "default", "rememberPosition": False})
        with mock.patch.dict(sys.modules, modules):
            self.module.enable(plugin, Settings)
            vm = ListVM()
            vm._addonsFilteredOrdered = []
            vm._addons = {}
            vm.updated = Action()
            vm._serrebiSources = None
            vm.getSelection = lambda: None
            stale = object()
            detailsVM = types.SimpleNamespace(listItem=stale)
            painted = []
            store = types.SimpleNamespace(
                listVM=vm, detailsVM=detailsVM, _filteredStatusKey=types.SimpleNamespace(name="AVAILABLE"),
                refresh=lambda: None,
            )
            dialog = object.__new__(Dialog)
            dialog._storeVM = store
            dialog.addonDetailsView = types.SimpleNamespace(_refresh=lambda: painted.append(detailsVM.listItem))
            dialog.onListTabPageChange(None)
            self.assertEqual([None], painted)

    def test_adapter_restores_date_sort_only_when_saved_state_has_it(self):
        modules, plugin, Dialog, ListVM, Settings, Field, Channel, Enabled, Action = self._makeAdapter()

        class Choice:
            def __init__(self, count=1):
                self.count = count
                self.selection = None

            def GetCount(self):
                return self.count

            def SetSelection(self, value):
                self.selection = value

        class Text:
            def ChangeValue(self, value):
                self.value = value

        class Check:
            def SetValue(self, value):
                self.value = value

        def run(state, configured=None, attribute="_serrebiDateSort"):
            self.config.conf["serrebiStore"].update({
                "browseMemory": "perTab", "browseAcrossRestarts": bool(state),
                "browseState": json.dumps({"stores": {"mirror": {"tabs": {"AVAILABLE": state}}}}),
            })
            with mock.patch.dict(sys.modules, modules):
                self.module.enable(plugin, Settings)
                vm = ListVM()
                vm._addonsFilteredOrdered = []
                vm._addons = {}
                vm.updated = Action()
                vm._sortByModelField = Field.displayName
                vm._reverseSort = False
                vm._filterString = None
                vm._serrebiSources = None
                vm._serrebiDateSort = True
                vm._serrebiDownloadSort = True
                vm._serrebiSearchScope = "all"
                store = types.SimpleNamespace(
                    listVM=vm, _filteredStatusKey=types.SimpleNamespace(name="AVAILABLE"),
                    _filterChannelKey=Channel.STABLE, _filterEnabledDisabled=Enabled.ALL,
                    _filterIncludeIncompatible=False,
                    refresh=lambda: None,
                )
                dialog = object.__new__(Dialog)
                dialog._storeVM = store
                dialog._serrebiApplyTabDefaults = lambda: setattr(vm, "_serrebiDateSort", True)
                dialog._serrebiConfiguredDefaults = lambda: configured
                dialog.channelFilterCtrl = Choice(len(modules["addonStore.models.channel"]._channelFilters))
                dialog.enabledFilterCtrl = Choice(len(Enabled))
                dialog.includeIncompatibleCtrl = Check()
                dialog.searchFilterCtrl = Text()
                dialog.columnFilterCtrl = Choice(len(vm.sortableFields) * 2 + 2)
                dialog._setListLabels = lambda: None
                dialog.onListTabPageChange(None)
                return getattr(vm, attribute)

        self.assertTrue(run({}))
        # The list is shared by every tab: the last tab's download sort must not
        # leak into one saved without it, including state from before the key.
        self.assertIsNone(run({"dateSort": None}, attribute="_serrebiDownloadSort"))
        self.assertIsNone(run({"downloadSort": None}, attribute="_serrebiDownloadSort"))
        self.assertIsNone(run({"dateSort": None}))
        # A sort configured for the tab wins over a remembered one.
        self.assertTrue(run({"dateSort": None, "sort": "status"}, {"sort": "lastUpdated:desc"}))

    def test_adapter_source_filter_composes_with_native_order(self):
        modules, plugin, _, ListVM, Settings, _, _, _, _ = self._makeAdapter()
        with mock.patch.dict(sys.modules, modules):
            self.module.enable(plugin, Settings)
            vm = ListVM()
            vm._addonsFilteredOrdered = ["official", "unknown", "github"]
            vm._addons = {
                "official": types.SimpleNamespace(
                    model=types.SimpleNamespace(_serrebiStoreSource="Official"),
                ),
                "unknown": types.SimpleNamespace(model=types.SimpleNamespace()),
                "github": types.SimpleNamespace(model=types.SimpleNamespace(_serrebiStoreSource="GitHub")),
            }
            vm._serrebiSources = {"github", self.module._UNKNOWN_SOURCE}
            self.assertEqual(["unknown", "github"], vm._getFilteredSortedIds())
            vm._serrebiSources = set()
            self.assertEqual([], vm._getFilteredSortedIds())

    def test_download_filter_treats_zero_as_known_and_pauses_during_search(self):
        from helper.globalPlugins import _addonStoreChangelogs

        modules, plugin, _, ListVM, Settings, _, _, _, _ = self._makeAdapter()
        modules["fakepkg._addonStoreChangelogs"] = _addonStoreChangelogs
        self.module.__package__, self.module.__spec__ = "fakepkg", None
        with mock.patch.dict(sys.modules, modules):
            self.module.enable(plugin, Settings)
            vm = ListVM()
            vm._addonsFilteredOrdered = ["unknown", "zero"]
            vm._addons = {
                "unknown": types.SimpleNamespace(model=types.SimpleNamespace()),
                "zero": types.SimpleNamespace(model=types.SimpleNamespace(_serrebiAssetDownloadCount=0)),
            }
            vm._filterString = None
            vm._serrebiDownloadsOnly = True
            self.assertEqual(["zero"], vm._getFilteredSortedIds())
            vm._filterString = "query"
            self.assertEqual(["unknown", "zero"], vm._getFilteredSortedIds())

    def test_date_text_is_a_year_or_a_year_and_month(self):
        bound = self.module._dateBound
        self.assertEqual([(2026, 1), (2026, 12)], [bound("2026"), bound(" 2026 ", True)])
        for text in ("2026/03", "2026/3", "2026-03"):
            self.assertEqual([(2026, 3), (2026, 3)], [bound(text), bound(text, True)])
        self.assertIsNone(bound(" "))
        for text in ("26", "2026/13", "2026/0", "2026/03/01", "March 2026", "2026/"):
            with self.assertRaises(ValueError, msg=text):
                bound(text)
        self.assertEqual({"lastUpdated": ["2025", ""]}, self.module._validDates({
            "firstPublished": ["soon", ""], "lastUpdated": ["2025", ""], "other": ["2025", "2025"],
        }))
        for broken in (None, [], {"lastUpdated": "2025"}, {"lastUpdated": [2025, 2026]}, {"lastUpdated": ["2025"]}):
            self.assertEqual({}, self.module._validDates(broken))

    def test_date_filters_combine_and_hide_unknown_dates(self):
        from datetime import datetime
        from helper.globalPlugins import _addonStoreChangelogs

        modules, plugin, Dialog, ListVM, Settings, Field, Channel, Enabled, Action = self._makeAdapter()
        modules["fakepkg._addonStoreChangelogs"] = _addonStoreChangelogs
        self.module.__package__, self.module.__spec__ = "fakepkg", None
        stamp = lambda *date: int(datetime(*date).timestamp() * 1000)

        def item(first, updated):
            return types.SimpleNamespace(model=types.SimpleNamespace(
                originalPublicationTime=first, submissionTime=updated))

        with mock.patch.dict(sys.modules, modules):
            self.module.enable(plugin, Settings)
            vm = ListVM()
            vm._addons = {
                "old": item(stamp(2025, 12, 31, 23, 59), stamp(2026, 5, 1)),
                "january": item(stamp(2026, 1, 1), stamp(2026, 3, 31, 23, 59)),
                "december": item(stamp(2026, 12, 31, 23, 59), stamp(2026, 12, 31)),
                "unknown": item(None, None),
            }
            vm._addonsFilteredOrdered = list(vm._addons)
            vm._filterString = None
            for ranges, expected in (
                ({}, ["old", "january", "december", "unknown"]),
                ({"firstPublished": ["", ""]}, ["old", "january", "december"]),
                ({"firstPublished": ["2026", "2026"]}, ["january", "december"]),
                ({"firstPublished": ["", "2025"]}, ["old"]),
                ({"lastUpdated": ["2026/04", ""]}, ["old", "december"]),
                ({"firstPublished": ["2026", ""], "lastUpdated": ["2026/03", "2026/03"]}, ["january"]),
                ({"lastUpdated": ["2027", "2026"]}, []),
            ):
                vm._serrebiDates = ranges
                self.assertEqual(expected, vm._getFilteredSortedIds(), ranges)

    def test_exclude_unknown_follows_the_active_sort(self):
        from helper.globalPlugins import _addonStoreChangelogs

        modules, plugin, _, ListVM, Settings, _, _, _, _ = self._makeAdapter()
        modules["fakepkg._addonStoreChangelogs"] = _addonStoreChangelogs
        self.module.__package__, self.module.__spec__ = "fakepkg", None
        with mock.patch.dict(sys.modules, modules), mock.patch.dict(
                sys.modules, {"config": self.config, "wx": self.module.wx}):
            from helper.globalPlugins import _addonStoreKeys
            sys.modules["fakepkg._addonStoreKeys"] = _addonStoreKeys
            self.module.enable(plugin, Settings)
            vm = ListVM()
            vm._addonsFilteredOrdered = ["counted", "dated", "neither"]
            vm._addons = {
                "counted": types.SimpleNamespace(model=types.SimpleNamespace(_serrebiAssetDownloadCount=0)),
                "dated": types.SimpleNamespace(model=types.SimpleNamespace(
                    originalPublicationTime=1600000000000)),
                "neither": types.SimpleNamespace(model=types.SimpleNamespace()),
            }
            vm._filterString = "query"
            vm._sortByModelField = types.SimpleNamespace(name="displayName")
            vm._serrebiDownloadSort = True
            vm._serrebiFirstPublishedSort = None
            self.assertEqual(["counted", "dated", "neither"], vm._getFilteredSortedIds())
            vm._serrebiExcludeUnknown = True
            self.assertEqual(["counted"], vm._getFilteredSortedIds())
            vm._serrebiDownloadSort, vm._serrebiFirstPublishedSort = None, False
            self.assertEqual(["dated"], vm._getFilteredSortedIds())
            vm._serrebiFirstPublishedSort = None
            self.assertEqual(["counted", "dated", "neither"], vm._getFilteredSortedIds())
