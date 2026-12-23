"""Store-separated browsing memory, source filtering and spoken column order."""

import importlib
import json
import re
import weakref
from typing import Any

import wx
import addonHandler
import config

addonHandler.initTranslation()

_UNKNOWN_SOURCE = "__unknown__"
_MEMORY_MODES = ("default", "shared", "perTab")
_STATE_LIMIT = 64
_SPEC = {
	"browseMemory": "option('default', 'shared', 'perTab', default='default')",
	"browseAcrossRestarts": "boolean(default=False)",
	"rememberTab": "boolean(default=False)",
	"rememberPosition": "boolean(default=False)",
	"includeIncompatibleUpdate": "boolean(default=False)",
	"browseState": "string(default='{}')",
	"columnOrder": "string_list(default=list())",
	"hiddenColumns": "string_list(default=list())",
}


def _isSecure() -> bool:
	try:
		import globalVars
		return bool(globalVars.appArgs.secure)
	except (ImportError, AttributeError):
		return True


def _getSetting(name: str) -> Any:
	defaults = {
		"browseMemory": "default", "browseAcrossRestarts": False,
		"rememberTab": False, "rememberPosition": False,
		"includeIncompatibleUpdate": False, "browseState": "{}",
		"columnOrder": [], "hiddenColumns": [],
	}
	try:
		value = config.conf["serrebiStore"].get(name, defaults[name])
	except (KeyError, TypeError, AttributeError):
		return defaults[name]
	if name == "browseMemory":
		return value if value in _MEMORY_MODES else defaults[name]
	if name in ("browseAcrossRestarts", "rememberTab", "rememberPosition", "includeIncompatibleUpdate"):
		return value if isinstance(value, bool) else defaults[name]
	if name == "browseState":
		return value if isinstance(value, str) else defaults[name]
	if name in ("columnOrder", "hiddenColumns"):
		return [item for item in value if isinstance(item, str)] if isinstance(value, (list, tuple)) else []
	return value


def _decodeState(text: str) -> dict:
	try:
		data = json.loads(text) if len(text) <= 262144 else {}
		if not isinstance(data, dict) or data.get("version", 1) != 1:
			return {}
		stores = data.get("stores", {})
		result = {}
		for key, value in list(stores.items())[-_STATE_LIMIT:]:
			if not isinstance(value, dict):
				continue
			tabs = value.get("tabs", {})
			result[key] = {
				"lastTab": value.get("lastTab"),
				"shared": value.get("shared") if isinstance(value.get("shared"), dict) else {},
				"tabs": {name: snapshot for name, snapshot in tabs.items() if isinstance(snapshot, dict)}
				if isinstance(tabs, dict) else {},
			}
		return result
	except (TypeError, ValueError, AttributeError):
		return {}


def _sourceKey(model: Any) -> str:
	text = getattr(model, "_serrebiStoreSource", "")
	return text.strip().casefold() if isinstance(text, str) and text.strip() else _UNKNOWN_SOURCE


#: Columns added after a user may already have saved a layout. They stay hidden
#: until the user checks them, so an upgrade never changes what is spoken.
_OPT_IN_COLUMNS = ("firstPublished", "disabled", "downloadCount")
#: Columns the helper computes itself; NVDA cannot sort by them.
_OWN_COLUMNS = ("source", "firstPublished", "disabled", "downloadCount")


def _hiddenColumns(order: list[str], hidden: list[str]) -> list[str]:
	"""Saved hidden columns plus opt-in columns the saved layout never listed."""
	return list(hidden) + [name for name in _OPT_IN_COLUMNS if name not in order]


def _layoutFields(fields: list, order: list[str], hidden: list[str]) -> list:
	"""Return visual map without modifying native fields or validation."""
	byName = {field.name: field for field in fields}
	byName["source"] = "source"
	byName["firstPublished"] = "firstPublished"
	byName["disabled"] = "disabled"
	byName["downloadCount"] = "downloadCount"
	hidden = set(hidden) - {"displayName"}
	names = []
	for name in list(order) + list(byName):
		if name in byName and name not in hidden and name not in names:
			names.append(name)
	return [byName[name] for name in names]


def _snapshot(dialog: Any) -> dict:
	store = dialog._storeVM
	vm = store.listVM
	selected = vm.selectedAddonId
	# A background refresh temporarily clears the native selection. Keep the
	# stable target until its pending restore has either completed or been
	# cancelled by an actual user selection.
	if selected is None and isinstance(getattr(vm, "_serrebiPendingSelection", None), str):
		selected = vm._serrebiPendingSelection
	return {
		"sort": vm._sortByModelField.name, "reverse": bool(vm._reverseSort),
		"search": vm._filterString or "", "scope": getattr(vm, "_serrebiSearchScope", "all"),
		"channel": store._filterChannelKey.name, "enabled": store._filterEnabledDisabled.name,
		"incompatible": bool(store._filterIncludeIncompatible),
		"sources": sorted(vm._serrebiSources) if getattr(vm, "_serrebiSources", None) is not None else None,
		"downloadsOnly": getattr(vm, "_serrebiDownloadsOnly", False),
		"excludeUnknown": getattr(vm, "_serrebiExcludeUnknown", False),
		"dates": dict(getattr(vm, "_serrebiDates", {})),
		"selected": selected,
		"dateSort": getattr(vm, "_serrebiDateSort", None),
		"publicationSort": getattr(vm, "_serrebiFirstPublishedSort", None),
		"downloadSort": getattr(vm, "_serrebiDownloadSort", None),
	}


def _sortValueUnknown(vm: Any, item: Any) -> bool:
	"""True when the active sort has no value for this add-on in its catalog."""
	from ._addonStoreChangelogs import downloadCount, publicationTime, updatedTime, _unknownSortText
	from ._addonStoreKeys import _activeSortKey
	key = _activeSortKey(vm)
	if key == "downloadCount":
		return downloadCount(item.model) is None
	if key == "firstPublished":
		return publicationTime(item.model) is None
	if key == "lastUpdated":
		return updatedTime(item.model) is None
	if key in ("displayName", "searchRank"):
		return False
	return _unknownSortText(vm._getAddonFieldText(item, vm._sortByModelField))


#: Date filters, in Tab order.
_DATE_FILTERS = ("firstPublished", "lastUpdated")


def _dateBound(text: str, end: bool = False) -> tuple[int, int] | None:
	"""(year, month) of "yyyy" or "yyyy/mm"; None when empty, ValueError otherwise."""
	text = text.strip()
	if not text:
		return None
	match = re.fullmatch(r"(\d{4})(?:[/-](\d{1,2}))?", text)
	month = int(match[2]) if match and match[2] else (12 if end else 1)
	if not match or not 1 <= month <= 12:
		raise ValueError(text)
	return int(match[1]), month


def _validDates(value: Any) -> dict:
	"""The {filter: [from, to]} entries that can be applied."""
	result = {}
	for key in _DATE_FILTERS:
		pair = value.get(key) if isinstance(value, dict) else None
		if not isinstance(pair, (list, tuple)) or len(pair) != 2 or not all(isinstance(text, str) for text in pair):
			continue
		try:
			_dateBound(pair[0]), _dateBound(pair[1], True)
		except ValueError:
			continue
		result[key] = list(pair)
	return result


def _inDateRange(model: Any, key: str, first: tuple | None, last: tuple | None) -> bool:
	"""True when the date the column shows is known and within the months given."""
	from datetime import datetime
	from ._addonStoreChangelogs import publicationTime, updatedTime
	stamp = (publicationTime if key == "firstPublished" else updatedTime)(model)
	if not stamp:
		return False
	try:
		date = datetime.fromtimestamp(stamp / 1000)
	except (ValueError, OverflowError, OSError):
		return False
	month = (date.year, date.month)
	return (first is None or month >= first) and (last is None or month <= last)


def _parentSizer(sizer: Any, target: Any):
	"""(sizer, index) holding ``target`` as a child sizer, searched depth first."""
	for index, item in enumerate(sizer.GetChildren()):
		child = item.GetSizer()
		if child is target:
			return sizer, index
		if child is not None:
			found = _parentSizer(child, target)
			if found is not None:
				return found
	return None


def _sortFields(vm: Any) -> list:
	return list(getattr(vm, "sortableFields", vm.presentedFields))


def _tabName(dialog: Any) -> str:
	logical = getattr(dialog, "_serrebiLogicalTab", None)
	return logical() if callable(logical) else dialog._storeVM._filteredStatusKey.name


def _forceIncompatibleUpdate(dialog: Any) -> None:
	"""Check "Include incompatible" on the Updatable tab when the setting asks for it."""
	if not _getSetting("includeIncompatibleUpdate") or _tabName(dialog) != "UPDATE":
		return
	store = dialog._storeVM
	control = getattr(dialog, "includeIncompatibleCtrl", None)
	if control is None:
		return
	store._filterIncludeIncompatible = True
	control.SetValue(True)


class SourceFilterDialog(wx.Dialog):
	def __init__(self, parent: Any, viewModel: Any):
		# Translators: Dialog for filtering the add-on list by source and download-count availability.
		super().__init__(parent, title=_("Filter add-on sources and downloads"))
		sizer = wx.BoxSizer(wx.VERTICAL)
		# Translators: Source filter for add-ons without catalog provenance.
		labels = {_UNKNOWN_SOURCE: _("Unknown source")}
		for item in viewModel._addons.values():
			key = _sourceKey(item.model)
			# Translators: Add-ons whose cached metadata does not name a catalog source.
			labels[key] = getattr(item.model, "_serrebiStoreSource", "") or _("Unknown source")
		self.keys = sorted(labels)
		# Translators: Display all catalog sources, including newly loaded sources.
		self.allCheck = wx.CheckBox(self, label=_("Show &all sources"))
		self.allCheck.SetValue(getattr(viewModel, "_serrebiSources", None) is None)
		sizer.Add(self.allCheck, flag=wx.ALL, border=8)
		# Translators: Label for the list of individual source checkboxes.
		sizer.Add(wx.StaticText(self, label=_("&Sources to show:")), flag=wx.LEFT, border=8)
		from gui import nvdaControls
		# NVDA's checklist speaks checked state; plain wx.CheckListBox does not.
		self.list = nvdaControls.CustomCheckListBox(self, choices=[labels[key] for key in self.keys])
		self.list.SetMinSize((440, 210))
		selected = getattr(viewModel, "_serrebiSources", None)
		for index, key in enumerate(self.keys):
			self.list.Check(index, selected is None or key in selected)
		self.list.Enable(not self.allCheck.IsChecked())
		self.allCheck.Bind(wx.EVT_CHECKBOX, lambda evt: self.list.Enable(not self.allCheck.IsChecked()))
		sizer.Add(self.list, proportion=1, flag=wx.EXPAND | wx.ALL, border=8)
		self.downloadsOnly = wx.CheckBox(self, label=_("While browsing, show only add-ons with &download counts"))
		self.downloadsOnly.SetValue(getattr(viewModel, "_serrebiDownloadsOnly", False))
		sizer.Add(self.downloadsOnly, flag=wx.ALL, border=8)
		sizer.Add(self.CreateButtonSizer(wx.OK | wx.CANCEL), flag=wx.ALL, border=8)
		self.SetSizerAndFit(sizer)


def _tabThroughStore(dialog, event):
	if (event.GetKeyCode() != wx.WXK_TAB or event.ControlDown()
			or event.AltDown() or event.MetaDown()):
		event.Skip()
		return
	# On Windows, notebook and nested panel navigation can use native HWND
	# order instead of wx's child list. Use the same sequence in both directions.
	# Filters come before the list: sort, channel and compatibility are set
	# first, then the list that follows them is read. The search choice keeps
	# Search before it and the list after it, one keystroke each way.
	details = getattr(dialog, "addonDetailsView", None)
	stops = [
		dialog.addonListTabs,
		dialog.columnFilterCtrl,
		dialog.channelFilterCtrl,
		dialog.includeIncompatibleCtrl,
		dialog.enabledFilterCtrl,
		getattr(dialog, "_serrebiExcludeUnknownCtrl", None),
		*(control for controls in getattr(dialog, "_serrebiDateCtrls", {}).values() for control in controls),
		dialog.searchFilterCtrl,
		getattr(dialog, "_serrebiSearchScopeCtrl", None),
		dialog.addonListView,
		getattr(details, "descriptionTextCtrl", None),
		getattr(details, "actionsButton", None),
		getattr(details, "otherDetailsTextCtrl", None),
	]
	footer = dialog.externalInstallButton.GetContainingSizer()
	stops.extend(item.GetWindow() for item in footer.GetChildren())
	stops.append(dialog.FindWindowById(wx.ID_CLOSE))
	stops = [stop for stop in stops if stop and stop.IsShownOnScreen() and stop.IsEnabled()]
	focus = wx.Window.FindFocus()
	if focus not in stops:
		event.Skip()
		return
	step = -1 if event.ShiftDown() else 1
	stops[(stops.index(focus) + step) % len(stops)].SetFocusFromKbd()


def enable(plugin: Any, settingsPanel: Any) -> None:
	if _isSecure():
		return
	config.conf.spec["serrebiStore"].update(_SPEC)
	dialogClass = importlib.import_module("gui.addonStoreGui.controls.storeDialog").AddonStoreDialog
	listModule = importlib.import_module("gui.addonStoreGui.viewModels.addonList")
	listClass = listModule.AddonListVM
	controlClass = importlib.import_module("gui.addonStoreGui.controls.addonList").AddonVirtualList
	statusModule = importlib.import_module("addonStore.models.status")
	channelModule = importlib.import_module("addonStore.models.channel")
	start = len(plugin._sourceSupportPatches)
	states = _decodeState(_getSetting("browseState")) if _getSetting("browseAcrossRestarts") else {}
	dialogs = weakref.WeakSet()
	active = [True]

	def persist():
		if not _getSetting("browseAcrossRestarts"):
			return
		import NVDAState
		if NVDAState.shouldWriteToDisk():
			config.conf["serrebiStore"]["browseState"] = json.dumps(
				{"version": 1, "stores": dict(list(states.items())[-_STATE_LIMIT:])},
				ensure_ascii=False,
			)

	def keyFor(dialog):
		return getattr(dialog, "_serrebiStoreKey", config.conf["addonStore"]["baseServerURL"])

	def save(dialog):
		if _isSecure() or getattr(dialog, "_serrebiRestoring", False):
			return
		key = keyFor(dialog)
		storeState = states.setdefault(key, {"tabs": {}})
		tab = getattr(dialog, "_serrebiCurrentTab", dialog._storeVM._filteredStatusKey.name)
		storeState["lastTab"] = tab
		snapshot = _snapshot(dialog)
		storeState.setdefault("tabs", {})[tab] = snapshot
		storeState["shared"] = snapshot
		persist()

	def saveFromVM(vm):
		"""Save a user selection without making a Store VM retain its dialog."""
		dialogRef = getattr(vm, "_serrebiBrowsingDialogRef", None)
		dialog = dialogRef() if callable(dialogRef) else None
		if dialog is not None:
			save(dialog)

	def restorePending(vm):
		if not active[0] or _isSecure():
			return
		addonId = getattr(vm, "_serrebiPendingSelection", None)
		if addonId in vm._addonsFilteredOrdered:
			vm._serrebiPendingSelection = None
			vm._serrebiApplyingSelection = True
			try:
				vm.setSelection(vm._addonsFilteredOrdered.index(addonId))
			finally:
				vm._serrebiApplyingSelection = False
			# resetListItems may already have notified the virtual list before this
			# delayed selection was applied; then only the selection needs syncing.
			# A row count that differs means its notification is still queued and
			# will draw this selection itself. A second full refresh re-announced
			# the restored row and refreshed the details pane again.
			dialogRef = getattr(vm, "_serrebiBrowsingDialogRef", None)
			dialog = dialogRef() if callable(dialogRef) else None
			control = getattr(dialog, "addonListView", None)
			index = vm._addonsFilteredOrdered.index(addonId)
			# A destroyed wx control is falsy.
			if (control and control.GetItemCount() == len(vm._addonsFilteredOrdered)
					and control.GetFirstSelected() != index):
				control._refreshSelection()
		elif not getattr(vm, "_isLoading", False):
			vm._serrebiPendingSelection = None

	def restore(dialog, refresh):
		store = dialog._storeVM
		vm = store.listVM
		storeState = states.get(keyFor(dialog), {})
		tab = _tabName(dialog)
		mode = _getSetting("browseMemory")
		state = storeState.get("shared", {}) if mode == "shared" else storeState.get("tabs", {}).get(tab, {})
		if not isinstance(state, dict):
			state = {}
		dialog._serrebiRestoring = True
		try:
			applyDefaults = getattr(dialog, "_serrebiApplyTabDefaults", None)
			if callable(applyDefaults):
				applyDefaults()
			# A sort or channel the user configured for this tab wins over memory;
			# memory fills in only what is left at NVDA's default.
			configured = getattr(dialog, "_serrebiConfiguredDefaults", None)
			configured = (configured() if callable(configured) else None) or {}
			if mode != "default":
				channels = list(channelModule._channelFilters) \
					if configured.get("channel", "native") == "native" else []
				for index, channel in enumerate(channels):
					if channel.name == state.get("channel") and index < dialog.channelFilterCtrl.GetCount():
						store._filterChannelKey = channel
						dialog.channelFilterCtrl.SetSelection(index)
				for index, enabled in enumerate(statusModule.EnabledStatus):
					if enabled.name == state.get("enabled"):
						store._filterEnabledDisabled = enabled
						dialog.enabledFilterCtrl.SetSelection(index)
				store._filterIncludeIncompatible = bool(state.get("incompatible", False))
				dialog.includeIncompatibleCtrl.SetValue(store._filterIncludeIncompatible)
				sources = state.get("sources")
				vm._serrebiSources = {source for source in sources if isinstance(source, str)} \
					if isinstance(sources, list) else None
				vm._serrebiDownloadsOnly = state.get("downloadsOnly") is True
				vm._serrebiExcludeUnknown = state.get("excludeUnknown") is True
				if getattr(dialog, "_serrebiExcludeUnknownCtrl", None):
					dialog._serrebiExcludeUnknownCtrl.SetValue(vm._serrebiExcludeUnknown)
				vm._serrebiDates = _validDates(state.get("dates"))
				text = state.get("search", "")
				text = text if isinstance(text, str) else ""
				dialog.searchFilterCtrl.ChangeValue(text)
				scopes = ("all", "title", "author", "description", "id", "source")
				vm._serrebiSearchScope = state.get("scope") if state.get("scope") in scopes else "all"
				if hasattr(dialog, "_serrebiSearchScopeCtrl"):
					dialog._serrebiSearchScopeCtrl.SetSelection(scopes.index(vm._serrebiSearchScope))
				vm.applyFilter(text)
				sortFields = _sortFields(vm) if configured.get("sort", "native") == "native" else []
				for index, field in enumerate(sortFields):
					# Relevance without search text is no order at all.
					if field.name == state.get("sort") and (text or field.name != "searchRank"):
						vm.setSortField(field, bool(state.get("reverse")))
						dialog.columnFilterCtrl.SetSelection(index * 2 + bool(state.get("reverse")))
				if "dateSort" in state and sortFields:
					dateSort = state["dateSort"]
					dateSort = dateSort if type(dateSort) is bool else None
					if dialog.columnFilterCtrl.GetCount() >= len(sortFields) * 2 + 2:
						vm._serrebiDateSort = dateSort
						if dateSort is not None:
							dialog.columnFilterCtrl.SetSelection(len(sortFields) * 2 + int(dateSort))
				if "publicationSort" in state and sortFields:
					publicationSort = state["publicationSort"]
					publicationSort = publicationSort if type(publicationSort) is bool else None
					if dialog.columnFilterCtrl.GetCount() >= len(sortFields) * 2 + 4:
						vm._serrebiFirstPublishedSort = publicationSort
						if publicationSort is not None:
							vm._serrebiDateSort = None
							dialog.columnFilterCtrl.SetSelection(len(sortFields) * 2 + 2 + int(publicationSort))
				if sortFields:
					# One list serves every tab, so a download sort left by the last tab
					# must be cleared even when this tab's state predates the key.
					downloadSort = state.get("downloadSort")
					if type(downloadSort) is not bool or dialog.columnFilterCtrl.GetCount() < len(sortFields) * 2 + 6:
						downloadSort = None
					vm._serrebiDownloadSort = downloadSort
					if downloadSort is not None:
						vm._serrebiDateSort = vm._serrebiFirstPublishedSort = None
						dialog.columnFilterCtrl.SetSelection(len(sortFields) * 2 + 4 + int(downloadSort))
				dialog._setListLabels()
			if _getSetting("rememberPosition"):
				positionState = storeState.get("tabs", {}).get(tab, {})
				vm._serrebiPendingSelection = positionState.get("selected")
			syncSort = getattr(dialog, "_serrebiSyncSortChoice", None)
			if callable(syncSort):
				syncSort()
			_forceIncompatibleUpdate(dialog)
			syncDates(dialog)
			refresh()
			if _getSetting("rememberPosition"):
				if tab not in ("AVAILABLE", "UPDATE"):
					wx.CallAfter(restorePending, vm)
		finally:
			dialog._serrebiRestoring = False

	originalTabChange = dialogClass.onListTabPageChange
	originalInit = dialogClass.__init__
	originalColumnChange = dialogClass.onColumnFilterChange
	originalChannelChange = dialogClass.onChannelFilterChange
	originalEnabledChange = dialogClass.onEnabledFilterChange
	originalIncompatibleChange = dialogClass.onIncompatibleFilterChange
	originalSearchChange = dialogClass.onFilterTextChange
	originalClose = dialogClass.onClose
	originalReset = listClass.resetListItems
	originalSetSelection = listClass.setSelection
	originalFilter = listClass._getFilteredSortedIds
	originalColumns = controlClass._refreshColumns
	originalText = controlClass.OnGetItemText
	originalClick = controlClass.OnColClick
	originalRefreshSelection = getattr(controlClass, "_refreshSelection", None)
	originalSettings = settingsPanel.makeSettings
	originalSave = settingsPanel.onSave
	originalTerminate = plugin.terminate

	def initDialog(dialog, *args, **kwargs):
		# These callbacks are owned by the wx dialog.  They must not close over it:
		# SettingsDialog deliberately keeps destroyed instances observable until all
		# strong references are gone, and a callback -> dialog cycle prevents the
		# Store from being opened again.
		dialogRef = weakref.ref(dialog)
		def saveReferencedDialog():
			dialog = dialogRef()
			if dialog is not None:
				save(dialog)
		dialog._serrebiSaveBrowsing = saveReferencedDialog
		key = config.conf["addonStore"]["baseServerURL"]
		dialog._serrebiStoreKey = key
		if _getSetting("rememberTab"):
			name = states.get(key, {}).get("lastTab")
			if len(args) <= 2 and kwargs.get("openToTab") is None:
				for tab in statusModule._statusFilters:
					if tab.name == name:
						kwargs["openToTab"] = tab
		resolver = getattr(dialog, "_serrebiResolveInitialTab", None)
		if callable(resolver) and len(args) <= 2 and kwargs.get("openToTab") is None:
			name = states.get(key, {}).get("lastTab") if _getSetting("rememberTab") else None
			kwargs["openToTab"] = resolver(name)
		originalInit(dialog, *args, **kwargs)
		addStoreButtons(dialog)
		addExcludeUnknown(dialog)
		addDateFilters(dialog)
		_forceIncompatibleUpdate(dialog)
		if getattr(dialog, "addonListTabs", None) is not None:
			def navigate(event):
				current = dialogRef()
				if current is not None:
					_tabThroughStore(current, event)
				else:
					event.Skip()
			dialog.Bind(wx.EVT_CHAR_HOOK, navigate)
		dialogs.add(dialog)
		dialog._storeVM.listVM._serrebiBrowsingDialogRef = dialogRef

	def tabChange(dialog, evt):
		if hasattr(dialog, "_serrebiCurrentTab"):
			save(dialog)
		dialog._storeVM.listVM._serrebiSources = None
		dialog._storeVM.listVM._serrebiDownloadsOnly = False
		dialog._storeVM.listVM._serrebiDates = {}
		dialog._storeVM.listVM._serrebiPendingSelection = None
		store = dialog._storeVM
		# Core looks the current sort up in the next tab's fields and raises
		# ValueError when that tab hides it, as Available hides Install date.
		target = getattr(dialog, "_statusFilterKey", None)
		for name, reverse in (("_sortByModelField", "_reverseSort"), ("_prevSortByModelField", "_prevReverseSort")):
			field = getattr(store.listVM, name, None)
			if getattr(field, "name", None) != "searchRank" and target in getattr(field, "hideStatuses", ()):
				setattr(store.listVM, name, listModule.AddonListField.displayName)
				setattr(store.listVM, reverse, False)
		refresh = store.refresh
		missing = object()
		ownRefresh = getattr(store, "__dict__", {}).get("refresh", missing)
		# Core refreshes immediately after resetting tab defaults. Suppress that
		# intermediate fetch and refresh once, after the saved filters are restored.
		store.refresh = lambda: None
		dialog._serrebiRestoring = True
		try:
			originalTabChange(dialog, evt)
			# Deferred search can swallow the programmatic EVT_TEXT generated by
			# core's SetValue(""). Apply the cleared filter and native sort reset.
			if getattr(store.listVM, "_filterString", None) and not dialog.searchFilterCtrl.GetValue():
				originalSearchChange(dialog, evt)
		finally:
			dialog._serrebiRestoring = False
			if ownRefresh is missing:
				del store.refresh
			else:
				store.refresh = ownRefresh
		dialog._serrebiCurrentTab = _tabName(dialog)
		restore(dialog, refresh)
		# Core clears the details only through a queued notification, so the
		# pane kept showing the previous tab's add-on (on opening, the first
		# Installed one) while the new list loaded. Paint the current selection
		# now; the queued update then finds nothing changed.
		details = getattr(dialog, "addonDetailsView", None)
		detailsVM = getattr(store, "detailsVM", None)
		if details and detailsVM is not None:
			detailsVM.listItem = store.listVM.getSelection()
			details._refresh()

	def announceCount(dialog, reloads=True):
		if _isSecure() or getattr(dialog, "_serrebiRestoring", False):
			return
		try:
			# Every wrapped handler calls store.refresh(). Speaking now would say
			# "No add-ons" while Available or Updatable is still loading; the
			# shared announcer waits for that background load to finish.
			# Filters of the loaded list pass reloads=False: no load follows.
			from ._addonStoreCustomization import announceCount as announceShared
			announceShared(dialog._storeVM, reloads=reloads)
		except Exception:
			# Announcement must never block filtering.
			pass

	def announceAfter(original):
		def wrapper(dialog, evt):
			result = original(dialog, evt)
			announceCount(dialog)
			return result
		return wrapper

	def saveAfter(original):
		def wrapper(dialog, evt):
			result = original(dialog, evt)
			save(dialog)
			return result
		return wrapper

	def incompatibleChange(dialog, evt):
		# "Always include" means the box cannot be turned off on the Updatable
		# tab while the setting is on; re-check it before the native handler reads it.
		_forceIncompatibleUpdate(dialog)
		return announceAfter(saveAfter(originalIncompatibleChange))(dialog, evt)

	def saveBeforeClose(dialog, evt):
		# This is bound by SettingsDialog during construction.  Saving here keeps
		# the controls valid and also covers a Store closed without a tab change.
		save(dialog)
		return originalClose(dialog, evt)

	def searchChange(dialog, evt):
		before = dialog._storeVM.listVM._filterString
		result = originalSearchChange(dialog, evt)
		# Deferred-search mode deliberately swallows EVT_TEXT. Persist only the
		# effective VM filter after core has actually applied it.
		if dialog._storeVM.listVM._filterString != before:
			save(dialog)
		return result

	def reset(vm, items):
		originalReset(vm, items)
		if getattr(vm, "_serrebiPendingSelection", None):
			wx.CallAfter(restorePending, vm)

	def setSelection(vm, index):
		applying = getattr(vm, "_serrebiApplyingSelection", False)
		if not applying:
			vm._serrebiPendingSelection = None
		result = originalSetSelection(vm, index)
		# User selection is otherwise only captured when another filter or tab is
		# changed.  Record it immediately, while ignoring native list refreshes.
		if not applying:
			saveFromVM(vm)
		return result

	def refreshSelection(control):
		vm = control._addonsListVM
		previous = getattr(vm, "_serrebiApplyingSelection", False)
		# Core emits selection events while synchronizing its list, including
		# deselection for an empty loading list. Those are not user intervention.
		vm._serrebiApplyingSelection = True
		try:
			return originalRefreshSelection(control)
		finally:
			vm._serrebiApplyingSelection = previous

	def filtered(vm):
		ordered = originalFilter(vm)
		sources = getattr(vm, "_serrebiSources", None)
		addons = vm._addons
		matching = [
			addonId for addonId in ordered
			if addonId in addons and (sources is None or _sourceKey(addons[addonId].model) in sources)
		]
		if getattr(vm, "_serrebiExcludeUnknown", False):
			matching = [addonId for addonId in matching if not _sortValueUnknown(vm, addons[addonId])]
		for key, (first, last) in getattr(vm, "_serrebiDates", {}).items():
			first, last = _dateBound(first), _dateBound(last, True)
			matching = [addonId for addonId in matching if _inDateRange(addons[addonId].model, key, first, last)]
		if getattr(vm, "_serrebiDownloadsOnly", False) and not (vm._filterString or "").strip():
			from ._addonStoreChangelogs import downloadCount
			return [addonId for addonId in matching if downloadCount(addons[addonId].model) is not None]
		return matching

	def columns(control):
		originalColumns(control)
		control._serrebiColumnMap = _layoutFields(
			control._addonsListVM.presentedFields, _getSetting("columnOrder"),
			_hiddenColumns(_getSetting("columnOrder"), _getSetting("hiddenColumns")),
		)
		layout = getattr(control.GetParent(), "_serrebiContextualLayout", None)
		if callable(layout):
			control._serrebiColumnMap = layout(control._serrebiColumnMap)
		control.ClearAll()
		for field in control._serrebiColumnMap:
			if field == "source":
				# Translators: The upstream catalog source column in the Add-on Store.
				label, width = _("Source"), 140
			elif field == "lastUpdated":
				label, width = _("Last updated"), 150
			elif field == "firstPublished":
				# Translators: Add-on Store column with the date of an add-on's first release.
				label, width = _("First published"), 150
			elif field == "disabled":
				# Translators: Add-on Store column that says Disabled for a disabled add-on, else nothing.
				label, width = _("Disabled"), 80
			elif field == "downloadCount":
				label, width = _("Release file downloads"), 150
			else:
				label, width = field.displayString, field.width or 100
			control.InsertColumn(control.GetColumnCount(), label, width=control.scaleSize(width))
		control.Layout()
		# ClearAll also clears a virtual list's item count. Column-only settings
		# changes must keep the existing native rows and selection visible.
		if hasattr(control, "_doRefresh"):
			control._doRefresh()

	def itemText(control, row, col):
		try:
			field = control._serrebiColumnMap[col]
			if field == "source":
				item = control._addonsListVM.getAddonAtIndex(row)
				return getattr(item.model, "_serrebiStoreSource", "")
			if field == "disabled":
				model = control._addonsListVM.getAddonAtIndex(row).model
				return _("Disabled") if getattr(model, "isDisabled", False) else ""
			if field == "firstPublished":
				from ._addonStoreChangelogs import publicationTime
				from datetime import datetime
				stamp = publicationTime(control._addonsListVM.getAddonAtIndex(row).model)
				return datetime.fromtimestamp(stamp / 1000).strftime("%Y-%m-%d") if stamp else _("Unknown")
			if field == "downloadCount":
				from ._addonStoreChangelogs import downloadCount
				count = downloadCount(control._addonsListVM.getAddonAtIndex(row).model)
				return _("Unknown") if count is None else format(count, "n")
			if field == "lastUpdated":
				from ._addonStoreChangelogs import formattedUpdate, updatedTime
				stamp = updatedTime(control._addonsListVM.getAddonAtIndex(row).model)
				return formattedUpdate(stamp) or _("Unknown")
			if getattr(field, "name", None) == "searchRank":
				item = control._addonsListVM.getAddonAtIndex(row)
				return str(item.searchRank(control._addonsListVM._filterString or ""))
			return originalText(control, row, control._addonsListVM.presentedFields.index(field))
		except (IndexError, KeyError, AssertionError, ValueError, OverflowError, OSError):
			return ""

	def columnClick(control, evt):
		if not hasattr(control, "_serrebiColumnMap"):
			return originalClick(control, evt)
		field = control._serrebiColumnMap[evt.GetColumn()]
		if field in _OWN_COLUMNS:
			return
		vm = control._addonsListVM
		reverse = not vm._reverseSort if vm._sortByModelField == field else False
		vm.setSortField(field, reverse)
		parent = control.GetParent()
		if hasattr(parent, "columnFilterCtrl"):
			parent.columnFilterCtrl.SetSelection(_sortFields(vm).index(field) * 2 + reverse)

	def addExcludeUnknown(dialog):
		incompatible = getattr(dialog, "includeIncompatibleCtrl", None)
		line = incompatible.GetContainingSizer() if incompatible is not None else None
		root = dialog.GetSizer() if line is not None else None
		# The filter line sits in the list half of a side-by-side split. Widening
		# it squeezed the details half until descriptions wrapped every letter,
		# so the checkbox takes its own row under that line.
		found = _parentSizer(root, line) if root is not None else None
		if found is None:
			return
		column, index = found
		# Translators: Store checkbox. Hides add-ons whose catalog has no value for
		# the current sort, such as no download count when sorting by downloads.
		box = wx.CheckBox(incompatible.GetParent(), label=_("E&xclude add-ons with unknown sort value"))
		box.SetValue(getattr(dialog._storeVM.listVM, "_serrebiExcludeUnknown", False))
		column.Insert(index + 1, box, flag=wx.TOP, border=5)
		# NVDA shows either Include incompatible or Enabled/disabled; both
		# come before this row.
		box.MoveAfterInTabOrder(getattr(dialog, "enabledFilterCtrl", None) or incompatible)
		dialog._serrebiExcludeUnknownCtrl = box
		dialogRef = weakref.ref(dialog)
		def toggle(evt):
			dialog = dialogRef()
			if dialog is None or not dialog:
				return
			vm = dialog._storeVM.listVM
			vm._serrebiExcludeUnknown = box.IsChecked()
			vm._serrebiPendingSelection = None
			vm.applyFilter(vm._filterString or "")
			save(dialog)
			announceCount(dialog, reloads=False)
		box.Bind(wx.EVT_CHECKBOX, toggle)
		dialog.Layout()

	def syncDates(dialog):
		"""Show the date filters that the list applies."""
		ranges = getattr(dialog._storeVM.listVM, "_serrebiDates", {})
		for key, (box, *fields) in getattr(dialog, "_serrebiDateCtrls", {}).items():
			box.SetValue(key in ranges)
			for field, text in zip(fields, ranges.get(key, ("", ""))):
				field.ChangeValue(text)
			showDates(dialog, key)

	def showDates(dialog, key):
		box, *fields = dialog._serrebiDateCtrls[key]
		for window in (*dialog._serrebiDateLabels[key], *fields):
			window.Show(box.IsChecked())
		dialog.Layout()

	def setDates(dialog, key, texts):
		vm = dialog._storeVM.listVM
		ranges = {name: value for name, value in getattr(vm, "_serrebiDates", {}).items() if name != key}
		if texts is not None:
			ranges[key] = texts
		vm._serrebiDates = ranges
		vm._serrebiPendingSelection = None
		vm.applyFilter(vm._filterString or "")
		save(dialog)
		announceCount(dialog, reloads=False)

	def toggleDates(dialog, key):
		box, *fields = dialog._serrebiDateCtrls[key]
		texts = None
		if box.IsChecked():
			# Dates typed before the box was unchecked come back with it.
			texts = _validDates({key: [field.GetValue().strip() for field in fields]}).get(key, ["", ""])
			for field, text in zip(fields, texts):
				field.ChangeValue(text)
		showDates(dialog, key)
		setDates(dialog, key, texts)

	def applyDates(dialog, key, entered):
		"""Apply typed dates: on Enter always, on leaving a field when they changed."""
		box, *fields = dialog._serrebiDateCtrls[key]
		# A tab change moves the focus while the next tab's filters are restored.
		if not box.IsChecked() or getattr(dialog, "_serrebiRestoring", False):
			return
		texts = [field.GetValue().strip() for field in fields]
		if key not in _validDates({key: texts}):
			import ui
			# Translators: Spoken when a date filter field holds something else.
			wx.CallAfter(ui.message, _("Type the date as yyyy or yyyy/mm, such as 2026 or 2026/03"))
		elif entered or getattr(dialog._storeVM.listVM, "_serrebiDates", {}).get(key) != texts:
			setDates(dialog, key, texts)

	def addDateFilters(dialog):
		incompatible = getattr(dialog, "includeIncompatibleCtrl", None)
		line = incompatible.GetContainingSizer() if incompatible is not None else None
		root = dialog.GetSizer() if line is not None else None
		found = _parentSizer(root, line) if root is not None else None
		if found is None:
			return
		column, index = found
		# Below the filter line and the exclude-unknown row, above Search.
		index += 2
		parent = incompatible.GetParent()
		dialog._serrebiDateCtrls, dialog._serrebiDateLabels = {}, {}
		dialogRef = weakref.ref(dialog)

		def bind(key, box, fields):
			def current():
				dialog = dialogRef()
				return dialog if dialog is not None and dialog and not dialog.IsBeingDeleted() else None

			def toggled(evt):
				dialog = current()
				if dialog is not None:
					toggleDates(dialog, key)

			def onKey(evt):
				dialog = current()
				if dialog is not None and evt.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
					# Not skipped: Enter must not press the dialog's default button.
					applyDates(dialog, key, True)
				else:
					evt.Skip()

			def left(evt):
				evt.Skip()
				dialog = current()
				if dialog is not None:
					applyDates(dialog, key, False)

			box.Bind(wx.EVT_CHECKBOX, toggled)
			for field in fields:
				field.Bind(wx.EVT_CHAR_HOOK, onKey)
				field.Bind(wx.EVT_KILL_FOCUS, left)

		for key, boxLabel, fieldLabels in (
			# Translators: Store checkbox that shows the two date fields named after it.
			("firstPublished", _("Filter by first &published"), (
				# Translators: Date field; the format must stay yyyy or yyyy/mm.
				_("Published from, yyyy or yyyy/mm:"),
				# Translators: Date field; the format must stay yyyy or yyyy/mm.
				_("Published to, yyyy or yyyy/mm:"),
			)),
			# Translators: Store checkbox that shows the two date fields named after it.
			("lastUpdated", _("Filter by &last updated"), (
				# Translators: Date field; the format must stay yyyy or yyyy/mm.
				_("Updated from, yyyy or yyyy/mm:"),
				# Translators: Date field; the format must stay yyyy or yyyy/mm.
				_("Updated to, yyyy or yyyy/mm:"),
			)),
		):
			box = wx.CheckBox(parent, label=boxLabel)
			column.Insert(index, box, flag=wx.TOP, border=5)
			labels, fields = [], []
			for offset, text in enumerate(fieldLabels, 1):
				# One field per row: a wider row would squeeze the details pane.
				# Windows names a field after the label created just before it.
				label = wx.StaticText(parent, label=text)
				field = wx.TextCtrl(parent)
				row = wx.BoxSizer(wx.HORIZONTAL)
				row.Add(label, flag=wx.ALIGN_CENTER_VERTICAL)
				row.Add(field, flag=wx.LEFT, border=5)
				column.Insert(index + offset, row, flag=wx.TOP, border=5)
				labels.append(label)
				fields.append(field)
			index += 3
			dialog._serrebiDateCtrls[key] = (box, *fields)
			dialog._serrebiDateLabels[key] = labels
			bind(key, box, fields)
		syncDates(dialog)

	def addStoreButtons(dialog):
		externalInstall = getattr(dialog, "externalInstallButton", None)
		sizer = externalInstall.GetContainingSizer() if externalInstall is not None else None
		if sizer is None:
			return
		# Translators: Opens the dialog for filtering by source and download-count availability.
		button = wx.Button(dialog, label=_("Filter so&urces and downloads..."))
		sizer.Add(button, flag=wx.LEFT, border=10)
		websiteFor = getattr(plugin, "_storeWebsite", None)
		website = websiteFor(keyFor(dialog)) if websiteFor is not None else None
		if website:
			webButton = wx.Button(dialog, label=_("View store on &web"))
			sizer.Add(webButton, flag=wx.LEFT, border=10)
			webButton.Bind(wx.EVT_BUTTON, lambda evt: wx.LaunchDefaultBrowser(website))
		dialog.Layout()
		dialogRef = weakref.ref(dialog)
		def choose(evt):
			if _isSecure():
				return
			dialog = dialogRef()
			if dialog is None or not dialog:
				return
			with SourceFilterDialog(dialog, dialog._storeVM.listVM) as chooser:
				if chooser.ShowModal() == wx.ID_OK:
					vm = dialog._storeVM.listVM
					vm._serrebiPendingSelection = None
					vm._serrebiDownloadsOnly = chooser.downloadsOnly.IsChecked()
					vm._serrebiSources = None if chooser.allCheck.IsChecked() else {
						key for index, key in enumerate(chooser.keys) if chooser.list.IsChecked(index)
						}
					vm.applyFilter(vm._filterString or "")
					save(dialog)
					announceCount(dialog, reloads=False)
		button.Bind(wx.EVT_BUTTON, choose)

	def makeSettings(panel, sizer):
		originalSettings(panel, sizer)
		from gui import guiHelper
		helper = guiHelper.BoxSizerHelper(panel, sizer=sizer)
		# Translators: Controls whether browsing filters reset, are shared or are kept per tab.
		panel._browseMode = helper.addLabeledControl(_("Browsing &memory:"), wx.Choice, choices=[
			# Translators: Reset store filters to the defaults.
			_("Always use defaults"),
			# Translators: Share last-used filters across the store tabs.
			_("Shared across tabs"),
			# Translators: Keep separate filters for each store tab.
			_("Separate for each tab"),
		])
		panel._browseMode.SetSelection(_MEMORY_MODES.index(_getSetting("browseMemory")))
		panel._browseChecks = {}
		for key, label in (
			# Translators: Persist browsing memory when NVDA configuration is saved.
			("browseAcrossRestarts", _("Remember browsing across &restarts")),
			# Translators: Open the store to its most recently used tab.
			("rememberTab", _("Remember the last &tab")),
			# Translators: Restore the selected add-on by its stable identifier.
			("rememberPosition", _("Remember the selected add-on &position")),
			# Translators: Keep Include incompatible add-ons checked on the Updatable tab.
			("includeIncompatibleUpdate", _("Always &include incompatible add-ons on the Updatable tab")),
		):
			check = wx.CheckBox(panel, label=label)
			check.SetValue(bool(_getSetting(key)))
			helper.addItem(check)
			panel._browseChecks[key] = check
		fields = [field for field in listModule.AddonListField if field.name != "searchRank"]
		byName = {field.name: field.displayString for field in fields}
		# Translators: The catalog-source column can be shown, hidden or moved.
		byName["source"] = _("Source")
		byName["firstPublished"] = _("First published")
		byName["disabled"] = _("Disabled")
		byName["downloadCount"] = _("Release file downloads")
		panel._columnNames = [
			field if isinstance(field, str) else field.name
			for field in _layoutFields(fields, _getSetting("columnOrder"), [])
		]
		# Translators: Settings checklist; checked columns are spoken/shown in this order.
		helper.addItem(wx.StaticText(panel, label=_("&Columns to show, in announcement order:")))
		from gui import nvdaControls
		# NVDA's checklist speaks checked state; plain wx.CheckListBox does not.
		panel._columnsList = nvdaControls.CustomCheckListBox(panel, choices=[byName[name] for name in panel._columnNames])
		hidden = _hiddenColumns(_getSetting("columnOrder"), _getSetting("hiddenColumns"))
		for index, name in enumerate(panel._columnNames):
			panel._columnsList.Check(index, name not in hidden or name == "displayName")
		panelRef = weakref.ref(panel)
		def onColumnCheck(evt):
			current = panelRef()
			if current is None:
				evt.Skip()
				return
			index = evt.GetInt()
			if current._columnNames[index] == "displayName" and not current._columnsList.IsChecked(index):
				current._columnsList.Check(index, True)
				import ui
				# Translators: Status spoken when the required Name column is unchecked.
				ui.message(_("The Name column must remain visible."))
		panel._columnsList.Bind(wx.EVT_CHECKLISTBOX, onColumnCheck)
		helper.addItem(panel._columnsList)
		def move(delta):
			current = panelRef()
			if current is None:
				return
			index = current._columnsList.GetSelection()
			other = index + delta
			if index < 0 or not 0 <= other < len(current._columnNames):
				return
			checked = {
				current._columnNames[i] for i in range(len(current._columnNames)) if current._columnsList.IsChecked(i)
			}
			current._columnNames[index], current._columnNames[other] = (
				current._columnNames[other], current._columnNames[index]
			)
			current._columnsList.Set([byName[name] for name in current._columnNames])
			for i, name in enumerate(current._columnNames):
				current._columnsList.Check(i, name in checked)
			current._columnsList.SetSelection(other)
			import ui
			# Translators: Spoken after moving a store column. The first value is the column name,
			# the second its one-based position and the third the total number of columns.
			ui.message(_("{column}, position {position} of {total}").format(
				column=byName[current._columnNames[other]], position=other + 1, total=len(current._columnNames),
			))
		for delta, label in (
			# Translators: Moves the selected column earlier in spoken/visual order.
			(-1, _("Move &up")),
			# Translators: Moves the selected column later in spoken/visual order.
			(1, _("Move &down")),
		):
			button = wx.Button(panel, label=label)
			button.Bind(wx.EVT_BUTTON, lambda evt, delta=delta: move(delta))
			helper.addItem(button)

	def saveSettings(panel):
		originalSave(panel)
		if _isSecure():
			return
		settings = config.conf["serrebiStore"]
		settings["browseMemory"] = _MEMORY_MODES[panel._browseMode.GetSelection()]
		for key, check in panel._browseChecks.items():
			settings[key] = check.IsChecked()
		settings["columnOrder"] = panel._columnNames
		settings["hiddenColumns"] = [
			name for index, name in enumerate(panel._columnNames)
			if not panel._columnsList.IsChecked(index) and name != "displayName"
		]
		persist()
		for dialog in list(dialogs):
			try:
				isBeingDeleted = getattr(dialog, "IsBeingDeleted", None)
				if not dialog or (callable(isBeingDeleted) and isBeingDeleted()):
					continue
			except RuntimeError:
				continue
			dialog.addonListView._refreshColumns()

	def terminate():
		active[0] = False
		originalTerminate()

	try:
		if originalRefreshSelection is not None:
			plugin._rememberPatch(controlClass, "_refreshSelection", refreshSelection)
		for owner, name, replacement in (
			(dialogClass, "__init__", initDialog), (dialogClass, "onClose", saveBeforeClose),
			(dialogClass, "onListTabPageChange", announceAfter(tabChange)),
			(dialogClass, "onColumnFilterChange", announceAfter(saveAfter(originalColumnChange))),
			(dialogClass, "onChannelFilterChange", announceAfter(saveAfter(originalChannelChange))),
			(dialogClass, "onEnabledFilterChange", announceAfter(saveAfter(originalEnabledChange))),
			(dialogClass, "onIncompatibleFilterChange", incompatibleChange),
			# No announcement per keystroke here: search text changes dozens of
			# times while typing, and a count after every character would drown
			# the user. The discrete filter changes above announce once each.
			(dialogClass, "onFilterTextChange", searchChange),
			(listClass, "resetListItems", reset), (listClass, "setSelection", setSelection),
			(listClass, "_getFilteredSortedIds", filtered),
			(controlClass, "_refreshColumns", columns), (controlClass, "OnGetItemText", itemText),
			(controlClass, "OnColClick", columnClick), (settingsPanel, "makeSettings", makeSettings),
			(settingsPanel, "onSave", saveSettings), (plugin, "terminate", terminate),
		):
			plugin._rememberPatch(owner, name, replacement)
	except Exception:
		active[0] = False
		for owner, name, original, replacement in reversed(plugin._sourceSupportPatches[start:]):
			if owner.__dict__.get(name) is replacement:
				setattr(owner, name, original)
		del plugin._sourceSupportPatches[start:]
		raise
