"""Semantic Store defaults, ordered tabs/sorts and native-model favourites."""
import builtins
import importlib
import json
import threading
import weakref

import config
import wx

_ = getattr(builtins, "_", lambda text: text)
TABS = ("INSTALLED", "UPDATE", "AVAILABLE", "INCOMPATIBLE", "FAVOURITES", "VOICES")
FAVOURITES = "FAVOURITES"
#: nvda.ru voices and speech models, from the mirror's voices.json.
VOICES = "VOICES"
#: Tabs built on NVDA's Available add-ons view.
_AVAILABLE_TABS = (FAVOURITES, VOICES)
_SPEC = {
	"tabOrder": "string_list(default=list())",
	"hiddenTabs": "string_list(default=list())",
	"sortOrder": "string_list(default=list())",
	"tabDefaults": "string(default='{}')",
	"sortOnEnter": "boolean(default=False)",
	"contextualColumns": "boolean(default=False)",
	"favourites": "string_list(default=list())",
}
_CUSTOM_SORTS = {
	"lastUpdated": "_serrebiDateSort",
	"firstPublished": "_serrebiFirstPublishedSort",
	"downloadCount": "_serrebiDownloadSort",
}


# NVDA offers these on the installed copy only, and hides them on catalogue rows
# (Available, Updatable, Favourites). Each gets an "installed version" twin that
# acts on the installed copy and shows only where NVDA's own is not offered:
# (NVDA's label, twin label, store handler, validity check on the installed row).
INSTALLED_ACTIONS = (
	("&Remove", "Remove &installed version", "removeAddon", "canUseRemoveAction"),
	("&Disable", "&Disable installed version", "disableAddon", "canUseDisableAction"),
	("&Enable", "&Enable installed version", "enableAddon", "canUseEnableAction"),
	("&Enable (override incompatibility)", "Enable installed version (&override incompatibility)",
		"enableOverrideIncompatibilityForAddon", "canUseEnableOverrideIncompatibilityAction"),
	("&Help", "Help for installed &version", "helpAddon", "help"),
)
INSTALLED_BATCH_ACTIONS = (
	("&Remove selected add-ons", "Remove selected &installed versions", "removeAddons", "canUseRemoveAction"),
	("&Disable selected add-ons", "&Disable selected installed versions", "disableAddons", "canUseDisableAction"),
	("&Enable selected add-ons", "&Enable selected installed versions", "enableAddons", "enable"),
)


def _nativeText(text):
	"""NVDA's own label for a store action, as its menus show it."""
	translate = getattr(builtins, "pgettext", None)
	return translate("addonStore", text) if callable(translate) else text


def _canUse(installed, check):
	if check == "help":
		model = installed.model._addonHandlerModel
		return model is not None and model.getDocFilePath() is not None
	if check == "enable":
		return installed.canUseEnableAction() or installed.canUseEnableOverrideIncompatibilityAction()
	return bool(getattr(installed, check)())


def _setSort(vm, key, update=False):
	"""Apply a semantic sort key such as "lastUpdated:desc"; False if this tab lacks it."""
	if key not in [entry[0] for entry in sortEntries(vm)]:
		return False
	fieldName, direction = key.split(":")
	if fieldName in _CUSTOM_SORTS:
		for name, attribute in _CUSTOM_SORTS.items():
			setattr(vm, attribute, direction == "desc" if name == fieldName else None)
		if update:
			vm._updateAddonListing()
			import core
			core.callLater(delay=0, callable=vm.updated.notify)
	else:
		fields = list(getattr(vm, "sortableFields", vm.presentedFields))
		vm.setSortField(next(field for field in fields if field.name == fieldName), direction == "desc")
	return True


def _speakCount(vm):
	count = vm.getCount()
	import ui
	ui.message(_("No add-ons") if not count else _("1 add-on") if count == 1
		else _("{count} add-ons").format(count=count))


def announceCount(store, reloads=False):
	"""Say how many add-ons the list shows once a search, sort, tab or filter lands.
	reloads: the change called store.refresh(). Available and Updatable then load
	in a background thread that sets _isLoading only once it runs, so the list is
	still empty here; the count is spoken when that load finishes (see loaded).
	A last load that already ended means none was started: the sorts this add-on
	appends only reorder the list."""
	thread = getattr(store, "_refreshAddonsThread", None)
	ended = thread is not None and thread.ident is not None and not thread.is_alive()
	if getattr(store.listVM, "_isLoading", False) or (
			reloads and not ended and store._filteredStatusKey.name in ("AVAILABLE", "UPDATE")):
		store._serrebiAnnounceCount = True
	elif not getattr(store, "_serrebiCountQueued", False):
		# Browsing and customization both wrap the same handlers: speak once.
		store._serrebiCountQueued = True
		def speak():
			store._serrebiCountQueued = False
			_speakCount(store.listVM)
		# After the native list and combo box updates already queued.
		wx.CallAfter(speak)


# NVDA's own default and the sort it picks itself while searching.
_NATIVE_SEARCH_SORTS = ("displayName:asc", "searchRank:asc", "searchRank:desc")


def _secure():
	try:
		import globalVars
		return bool(globalVars.appArgs.secure)
	except (ImportError, AttributeError):
		return True


def _setting(name, default):
	try:
		return config.conf["serrebiStore"].get(name, default)
	except (KeyError, AttributeError, TypeError):
		return default


def orderedKeys(saved, available):
	saved = saved if isinstance(saved, (list, tuple)) else []
	saved = [_dateAlias(key) for key in saved]
	return list(dict.fromkeys(key for key in [*saved, *available] if isinstance(key, str) and key in available))


def _dateAlias(key):
	return key.replace("publicationDate:", "lastUpdated:", 1) if isinstance(key, str) \
		and key in ("publicationDate:asc", "publicationDate:desc") else key


def tabOrder():
	return orderedKeys(_setting("tabOrder", []), TABS)


def hiddenTabs():
	value = _setting("hiddenTabs", [])
	return {key for key in value if key in TABS} if isinstance(value, (list, tuple)) else set()


def shownTabs():
	"""Tabs in display order without the hidden ones; never none at all."""
	return [key for key in tabOrder() if key not in hiddenTabs()] or tabOrder()


def nativeTab(key):
	"""NVDA's status filter name behind a tab."""
	return "AVAILABLE" if key in _AVAILABLE_TABS else key


def tabDefaults():
	text = _setting("tabDefaults", "{}")
	try:
		data = json.loads(text) if isinstance(text, str) and len(text) <= 65536 else {}
		return {key: {**value, "sort": _dateAlias(value["sort"])} if "sort" in value else value
			for key, value in data.items() if key in TABS and isinstance(value, dict)}
	except (ValueError, AttributeError, TypeError):
		return {}


def favouriteIds():
	values = _setting("favourites", [])
	if not isinstance(values, (list, tuple)):
		return set()
	return {value.strip().casefold() for value in values[:4096]
		if isinstance(value, str) and value.strip() and len(value) <= 256}


def _addonId(item):
	return str(getattr(item.model, "addonId", "")).strip().casefold()


def _sortKey(field, reverse=False):
	# Dev9 replaces the former first-publication presentation with the existing
	# Last updated sort. Preserve old semantic preferences through this alias.
	if field == "publicationDate":
		field = "lastUpdated"
	return "%s:%s" % (field, "desc" if reverse else "asc")


def sortEntries(vm):
	fields = list(getattr(vm, "sortableFields", vm.presentedFields))
	entries = []
	labels = list(vm._columnSortChoices)
	for index, field in enumerate(fields):
		if field.name == "publicationDate":
			continue
		for reverse in (False, True):
			logical = index * 2 + int(reverse)
			if logical < len(labels):
				entries.append((_sortKey(field.name, reverse), labels[logical], logical))
	for index, name in enumerate(_CUSTOM_SORTS, len(fields)):
		for reverse in (False, True):
			logical = index * 2 + int(reverse)
			if logical < len(labels):
				entries.append((_sortKey(name, reverse), labels[logical], logical))
	byKey = {entry[0]: entry for entry in entries}
	return [byKey[key] for key in orderedKeys(_setting("sortOrder", []), list(byKey))]


def activeSort(vm):
	for name in reversed(_CUSTOM_SORTS):
		attribute = _CUSTOM_SORTS[name]
		reverse = getattr(vm, attribute, None)
		if type(reverse) is bool:
			return _sortKey(name, reverse)
	return _sortKey(
		vm._sortByModelField.name, bool(vm._reverseSort),
	)


def contextualLayout(layout, vm):
	"""Name first, then every active sort value, including normally hidden relevance."""
	if _setting("contextualColumns", False) is not True:
		return layout
	fields = list(getattr(vm, "sortableFields", vm.presentedFields))
	byName = {field.name: field for field in fields}
	name = byName.get("displayName")
	active = activeSort(vm).split(":", 1)[0]
	if active == "lastUpdated":
		field = byName.get("publicationDate", "lastUpdated")
	elif active in _CUSTOM_SORTS:
		field = active
	else:
		field = byName.get(active)
	first = [item for item in (name, field) if item is not None]
	result = []
	seen = set()
	for item in [*first, *layout]:
		key = item if isinstance(item, str) else item.name
		if key not in seen:
			result.append(item)
			seen.add(key)
	return result


class SortOrderDialog(wx.Dialog):
	def __init__(self, parent, keys, labels, order):
		super().__init__(parent, title=_("Arrange sort choices"))
		from gui import guiHelper
		self.keys = orderedKeys(order, keys)
		self.labels = labels
		sizer = wx.BoxSizer(wx.VERTICAL)
		helper = guiHelper.BoxSizerHelper(self, sizer=sizer)
		self.list = helper.addLabeledControl(_("Sort choices in display &order:"), wx.ListBox,
			choices=[labels[key] for key in self.keys])
		self.list.SetMinSize((440, 240))
		self.list.SetSelection(0)
		dialogRef = weakref.ref(self)
		for delta, label in ((-1, _("Move sort choice &up")), (1, _("Move sort choice &down"))):
			button = helper.addItem(wx.Button(self, label=label))
			button.Bind(wx.EVT_BUTTON, lambda event, delta=delta: (
				current.move(delta) if (current := dialogRef()) is not None else event.Skip()
			))
		helper.addItem(self.CreateButtonSizer(wx.OK | wx.CANCEL))
		self.SetSizerAndFit(sizer)


	def move(self, delta):
		index = self.list.GetSelection()
		other = index + delta
		if index < 0 or not 0 <= other < len(self.keys):
			return
		self.keys[index], self.keys[other] = self.keys[other], self.keys[index]
		self.list.Set([self.labels[key] for key in self.keys])
		self.list.SetSelection(other)
		import ui
		ui.message(_("{item}, position {position} of {total}").format(
			item=self.labels[self.keys[other]], position=other + 1, total=len(self.keys),
		))


class PreferencesDialog(wx.Dialog):
	def __init__(self, parent, feature, draft):
		super().__init__(parent, title=_("Store tabs and defaults"))
		from gui import guiHelper
		self.feature = feature
		self.order = orderedKeys(draft["tabOrder"], TABS)
		self.hidden = set(draft.get("hiddenTabs", ()))
		self.defaults = {key: dict(value) for key, value in draft["tabDefaults"].items()}
		self.sortOrder = list(draft["sortOrder"])
		self.current = None
		dialogRef = weakref.ref(self)
		sizer = wx.BoxSizer(wx.VERTICAL)
		helper = guiHelper.BoxSizerHelper(self, sizer=sizer)
		from gui import nvdaControls
		# Translators: Checklist of the store's tabs; unchecked tabs are hidden.
		self.tabs = helper.addLabeledControl(_("&Tabs in display order, checked tabs are shown:"),
			nvdaControls.CustomCheckListBox, choices=[feature.tabLabel(key) for key in self.order])
		self._checkTabs()
		self.tabs.Bind(wx.EVT_CHECKLISTBOX, lambda event: (
			current.checkTab(event) if (current := dialogRef()) is not None else event.Skip()
		))
		self.tabs.SetMinSize((440, 160))
		for delta, label in ((-1, _("Move tab &up")), (1, _("Move tab &down"))):
			button = helper.addItem(wx.Button(self, label=label))
			button.Bind(wx.EVT_BUTTON, lambda event, delta=delta: (
				current.move(delta) if (current := dialogRef()) is not None else event.Skip()
			))
		self.sort = helper.addLabeledControl(_("Default &sort for this tab:"), wx.Choice, choices=[])
		self.channel = helper.addLabeledControl(_("Default &channel for this tab:"), wx.Choice, choices=[])
		button = helper.addItem(wx.Button(self, label=_("Arrange sort &choices...")))
		button.Bind(wx.EVT_BUTTON, lambda event: (
			current.arrangeSort(event) if (current := dialogRef()) is not None else event.Skip()
		))
		self.tabs.Bind(wx.EVT_LISTBOX, lambda event: (
			current.selectTab(event) if (current := dialogRef()) is not None else event.Skip()
		))
		self.tabs.SetSelection(0)
		self.selectTab()
		helper.addItem(self.CreateButtonSizer(wx.OK | wx.CANCEL))
		self.SetSizerAndFit(sizer)


	def saveTab(self):
		if self.current is None:
			return
		self.defaults[self.current] = {
			"sort": self.sortKeys[self.sort.GetSelection()],
			"channel": self.channelKeys[self.channel.GetSelection()],
		}


	def selectTab(self, event=None):
		self.saveTab()
		self.current = self.order[self.tabs.GetSelection()]
		entries = self.feature.settingSortEntries(self.current)
		self.sortKeys = ["native"] + [key for key, label in entries]
		self.sort.Set([_("NVDA default")] + [label for key, label in entries])
		channels = list(self.feature.channels._channelFilters)
		if nativeTab(self.current) in ("AVAILABLE", "UPDATE"):
			channels = [channel for channel in channels if channel.name != "EXTERNAL"]
		self.channelKeys = ["native"] + [channel.name for channel in channels]
		self.channel.Set([_("NVDA default")] + [channel.displayString for channel in channels])
		saved = self.defaults.get(self.current, {})
		self.sort.SetSelection(self.sortKeys.index(saved.get("sort")) if saved.get("sort") in self.sortKeys else 0)
		self.channel.SetSelection(self.channelKeys.index(saved.get("channel"))
			if saved.get("channel") in self.channelKeys else 0)


	def _checkTabs(self):
		for index, key in enumerate(self.order):
			self.tabs.Check(index, key not in self.hidden)

	def checkTab(self, event):
		key = self.order[event.GetInt()]
		if self.tabs.IsChecked(event.GetInt()):
			self.hidden.discard(key)
		elif len(self.hidden) + 1 >= len(self.order):
			self.tabs.Check(event.GetInt(), True)
			import ui
			# Translators: Spoken when unchecking the last shown store tab.
			ui.message(_("At least one tab must stay shown."))
		else:
			self.hidden.add(key)

	def move(self, delta):
		index = self.tabs.GetSelection()
		other = index + delta
		if index < 0 or not 0 <= other < len(self.order):
			return
		self.order[index], self.order[other] = self.order[other], self.order[index]
		self.tabs.Set([self.feature.tabLabel(key) for key in self.order])
		self._checkTabs()
		self.tabs.SetSelection(other)
		import ui
		ui.message(_("{item}, position {position} of {total}").format(
			item=self.feature.tabLabel(self.current), position=other + 1, total=len(self.order),
		))


	def arrangeSort(self, event):
		entries = self.feature.settingSortEntries(None)
		labels = dict(entries)
		with SortOrderDialog(self, list(labels), labels, self.sortOrder) as dialog:
			if dialog.ShowModal() == wx.ID_OK:
				self.sortOrder = list(dialog.keys)


	def result(self):
		self.saveTab()
		return {"tabOrder": list(self.order), "tabDefaults": self.defaults, "sortOrder": self.sortOrder,
			"hiddenTabs": [key for key in self.order if key in self.hidden]}


class _SelectionEvent:
	def __init__(self, selection, original=None):
		self.selection, self.original = selection, original

	def GetSelection(self):
		return self.selection

	def __getattr__(self, name):
		return getattr(self.original, name)


class CustomizationFeature:
	def __init__(self, plugin):
		self.plugin = plugin
		self.dialogs = weakref.WeakSet()
		self.active = True
		self.voices = None


	def tabLabel(self, key):
		if key == FAVOURITES:
			return _("Favourites")
		if key == VOICES:
			# Translators: Add-on Store tab listing nvda.ru voices and speech models.
			return _("Voice packs")
		return self.status._StatusFilterKey[key].displayString


	def settingSortEntries(self, tab):
		native = self.status._StatusFilterKey[nativeTab(tab)] if tab else None
		fields = [field for field in self.lists.AddonListField
			if field.name != "publicationDate" and (
				(field.name == "searchRank" and hasattr(self.lists.AddonListVM, "sortableFields"))
				or field.name != "searchRank" and (native is None or native not in field.hideStatuses))]
		entries = [(_sortKey(field.name, reverse), _("{column} ({direction})").format(
			column=field.displayString, direction=_("descending") if reverse else _("ascending"),
		)) for field in fields for reverse in (False, True)]
		entries += [(_sortKey("lastUpdated", reverse), _("Last updated ({direction})").format(
			direction=_("descending") if reverse else _("ascending"),
		)) for reverse in (False, True)]
		entries += [(_sortKey("firstPublished", reverse), _("First published ({direction})").format(
			direction=_("descending") if reverse else _("ascending"),
		)) for reverse in (False, True)]
		entries += [(_sortKey("downloadCount", reverse), _("Release file downloads ({direction})").format(
			direction=_("descending") if reverse else _("ascending"),
		)) for reverse in (False, True)]
		return entries


	def logicalTab(self, dialog):
		names = getattr(dialog, "_serrebiTabNames", None)
		index = dialog.addonListTabs.GetSelection() if hasattr(dialog, "addonListTabs") else -1
		return names[index] if names and 0 <= index < len(names) else dialog._storeVM._filteredStatusKey.name


	def syncSort(self, dialog):
		entries = sortEntries(dialog._storeVM.listVM)
		dialog._serrebiSortEntries = entries
		dialog.columnFilterCtrl.Set([entry[1] for entry in entries])
		key = activeSort(dialog._storeVM.listVM)
		keys = [entry[0] for entry in entries]
		if key in keys:
			dialog.columnFilterCtrl.SetSelection(keys.index(key))


	def applyDefaults(self, dialog):
		key = self.logicalTab(dialog)
		defaults = tabDefaults().get(key, {})
		store = dialog._storeVM
		vm = store.listVM
		channelName = defaults.get("channel", "native")
		if key in _AVAILABLE_TABS and channelName == "native":
			channelName = "ALL"
		for index, channel in enumerate(self.channels._channelFilters):
			if channel.name == channelName and index < dialog.channelFilterCtrl.GetCount():
				store._filterChannelKey = channel
				dialog.channelFilterCtrl.SetSelection(index)
		_setSort(vm, defaults.get("sort", "native"))
		self.syncSort(dialog)
		dialog._setListLabels()


	def configuredDefaults(self, dialog):
		return tabDefaults().get(self.logicalTab(dialog), {})


	def keepSort(self, dialog, key):
		"""NVDA switches to Relevance on every search and back on clearing it.
		Put back a sort the user chose (anything but NVDA's Name ascending)."""
		vm = dialog._storeVM.listVM
		if not _setSort(vm, key, update=True):
			return
		if vm.getCount():
			vm.setSelection(0)


	def announceCount(self, dialog, reloads=False):
		announceCount(dialog._storeVM, reloads)


	def refreshColumns(self, dialog):
		if hasattr(dialog, "addonListView"):
			dialog.addonListView._refreshColumns()


	def applySort(self, dialog, key, event=None):
		entry = next((entry for entry in sortEntries(dialog._storeVM.listVM) if entry[0] == key), None)
		if entry is None:
			return
		dialog._serrebiPendingSort = None
		self.originalColumnChange(dialog, _SelectionEvent(entry[2], event))
		self.syncSort(dialog)
		self.refreshColumns(dialog)
		# NVDA's sort change calls refresh(), reloading Available and Updatable.
		self.announceCount(dialog, reloads=True)


	def stageSort(self, dialog, key, event=None):
		if _setting("sortOnEnter", False) is True:
			dialog._serrebiPendingSort = key
			keys = [entry[0] for entry in dialog._serrebiSortEntries]
			if key in keys:
				dialog.columnFilterCtrl.SetSelection(keys.index(key))
			if event is not None and hasattr(event, "GetColumn"):
				dialog.columnFilterCtrl.SetFocus()
		else:
			self.applySort(dialog, key, event)


	def rebuildTabs(self, dialog):
		book = dialog.addonListTabs
		if not book.GetPageCount():
			return
		oldIndex = book.GetSelection()
		native = list(self.status._statusFilters)
		wanted = getattr(dialog, "_serrebiInitialTab", None)
		if wanted is None:
			wanted = native[max(oldIndex, 0)].name
		shown = shownTabs()
		if wanted not in shown:
			# NVDA asked for a hidden tab (an update notice opens Updatable).
			wanted = shown[0]
		page = book.GetPage(0)
		book.Unbind(wx.EVT_NOTEBOOK_PAGE_CHANGED)
		dialog._serrebiBuildingTabs = True
		book.Freeze()
		try:
			while book.GetPageCount():
				if not book.RemovePage(book.GetPageCount() - 1):
					raise RuntimeError("Cannot reorder Add-on Store tabs")
			dialog._serrebiTabNames = shown
			for key in dialog._serrebiTabNames:
				book.AddPage(page, self.tabLabel(key))
			book.ChangeSelection(dialog._serrebiTabNames.index(wanted))
		finally:
			book.Thaw()
			dialog._serrebiBuildingTabs = False
			dialogRef = weakref.ref(dialog)
			def onPageChanged(event):
				current = dialogRef()
				if current is not None:
					return current.onListTabPageChange(event)
				if event is not None:
					event.Skip()
			book.Bind(wx.EVT_NOTEBOOK_PAGE_CHANGED, onPageChanged, book)


	def keyPressed(self, dialog, event):
		key = event.GetKeyCode()
		if key in (ord("C"), ord("c")) and event.ControlDown() and not event.AltDown() and not event.ShiftDown():
			focus = wx.Window.FindFocus()
			if focus is dialog.addonListView:
				selected = dialog._storeVM.listVM.getSelection()
				for action in getattr(dialog._storeVM, "actionVMList", ()):
					if getattr(action, "_serrebiShareAction", False) and selected is not None:
						action.actionTarget = selected
						if action.isValid:
							action.actionHandler(selected)
							return
		if event.ControlDown() and not event.AltDown() and not event.ShiftDown() and ord("1") <= key <= ord("9"):
			index = key - ord("1")
			if index < len(dialog._serrebiTabNames):
				if index != dialog.addonListTabs.GetSelection():
					dialog.addonListTabs.ChangeSelection(index)
					dialog.onListTabPageChange(None)
				# Focus usually ends on the list it started from, so NVDA is silent.
				import ui
				ui.message(self.tabLabel(dialog._serrebiTabNames[index]))
				dialog.addonListView.SetFocus()
				return
		if (key in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) and wx.Window.FindFocus() is dialog.searchFilterCtrl
				and getattr(self.plugin, "_searchAsYouType", True)):
			# Typing already filtered; Enter only reports the result. (Deferred
			# search applies on Enter and reports through onFilterTextChange.)
			self.announceCount(dialog)
		if key in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) and wx.Window.FindFocus() is dialog.columnFilterCtrl:
			pending = getattr(dialog, "_serrebiPendingSort", None)
			if pending:
				self.applySort(dialog, pending, event)
				return
		event.Skip()


	def loadVoices(self):
		"""Load voices.json once; refresh every open Voice packs tab when it lands."""
		if self.voices is None:
			return
		feature = self

		def loaded():
			if feature.voices.failed:
				import ui
				# Translators: The Voice packs tab could not load its list.
				ui.message(_("Voice packs could not be loaded. Switch tabs to try again."))
			for dialog in list(feature.dialogs):
				try:
					if dialog.IsBeingDeleted() or not getattr(dialog._storeVM, "_serrebiVoices", False):
						continue
				except RuntimeError:
					continue
				vm = dialog._storeVM
				vm.listVM.resetListItems(vm._createListItemVMs())
				vm.detailsVM.listItem = vm.listVM.getSelection()
				wx.CallAfter(_speakCount, vm.listVM)

		self.voices.load(loaded)

	def installedItem(self, store, item):
		if item is None:
			return None
		for channel in store._installedAddons.values():
			for model in channel.values():
				if str(model.addonId).casefold() == _addonId(item):
					return self.lists.AddonListItemVM(model=model,
						status=self.status.getStatus(model, self.status._StatusFilterKey.INSTALLED))
		return None


	def addSettingsButton(self, dialog, settingsPanel):
		"""Open this add-on's settings panel from the Store, beside Install from external source."""
		anchor = getattr(dialog, "externalInstallButton", None)
		sizer = anchor.GetContainingSizer() if anchor is not None else None
		if _secure() or sizer is None:
			return
		button = wx.Button(dialog, label=_("Store settin&gs..."))
		sizer.Add(button, flag=wx.LEFT, border=10)
		button.Bind(wx.EVT_BUTTON, settingsPanel.open)
		dialog.Layout()


	def installedTwinValid(self, store, item, nativeAction, check):
		"""Offer the installed copy's action only where NVDA hides its own for this row."""
		if _secure() or (nativeAction is not None and nativeAction._validCheck(item)):
			return False
		installed = self.installedItem(store, item)
		return installed is not None and _canUse(installed, check)


	def toggleFavourite(self, store, item, add):
		if not self.active or _secure() or item is None:
			return
		ids = favouriteIds()
		identifier = _addonId(item)
		if not identifier:
			return
		if add:
			if len(ids) >= 4096 and identifier not in ids:
				import ui
				ui.message(_("The favourites list is full."))
				return
			ids.add(identifier)
		else:
			ids.discard(identifier)
		config.conf["serrebiStore"]["favourites"] = sorted(ids)
		import ui
		ui.message(_("Added to favourites.") if add else _("Removed from favourites."))
		# Rebuild only existing native models; marking does not cause a network fetch.
		for dialog in list(self.dialogs):
			if dialog.IsBeingDeleted():
				continue
			if getattr(dialog._storeVM, "_serrebiFavourites", False):
				vm = dialog._storeVM
				vm.listVM.resetListItems(vm._createListItemVMs())
				vm.detailsVM.listItem = vm.listVM.getSelection()
			else:
				for action in dialog._storeVM.actionVMList:
					if hasattr(action, "_notify"):
						action._notify()


	def favouriteRows(self, store, nativeRows):
		ids = favouriteIds()
		rows = [item for item in nativeRows if _addonId(item) in ids]
		catalogIds = {_addonId(item) for item in rows}
		for channel, models in store._installedAddons.items():
			if channel not in self.channels._channelFilters[store._filterChannelKey]:
				continue
			for model in models.values():
				identifier = str(model.addonId).casefold()
				if identifier not in ids or identifier in catalogIds or model.legacy:
					continue
				if not store._filterByEnabledKey(model):
					continue
				rows.append(self.lists.AddonListItemVM(model=model,
					status=self.status.getStatus(model, self.status._StatusFilterKey.AVAILABLE)))
		return rows


	def enable(self, settingsPanel):
		if _secure():
			return
		config.conf.spec["serrebiStore"].update(_SPEC)
		self.status = importlib.import_module("addonStore.models.status")
		self.channels = importlib.import_module("addonStore.models.channel")
		self.lists = importlib.import_module("gui.addonStoreGui.viewModels.addonList")
		stores = importlib.import_module("gui.addonStoreGui.viewModels.store")
		dialogs = importlib.import_module("gui.addonStoreGui.controls.storeDialog")
		controls = importlib.import_module("gui.addonStoreGui.controls.addonList")
		actions = importlib.import_module("gui.addonStoreGui.viewModels.action")
		menus = importlib.import_module("gui.addonStoreGui.controls.actions")
		dialogClass = dialogs.AddonStoreDialog
		feature = self
		originalInit = dialogClass.__init__
		originalControls = dialogClass._createFilterControls
		originalTab = dialogClass.onListTabPageChange
		originalStatus = dialogClass._statusFilterKey
		originalTitle = dialogClass._titleText
		originalLabel = dialogClass._listLabelText
		originalToggle = dialogClass._toggleFilterControls
		originalSearch = dialogClass.onFilterTextChange
		self.originalColumnChange = dialogClass.onColumnFilterChange
		originalColumnClick = controls.AddonVirtualList.OnColClick
		originalRows = stores.AddonStoreVM._createListItemVMs
		originalActions = stores.AddonStoreVM._makeActionsList
		originalChannel = dialogClass.onChannelFilterChange
		originalLoad = stores.AddonStoreVM._getAvailableAddonsInBG

		def init(dialog, *args, **kwargs):
			dialogRef = weakref.ref(dialog)
			def resolveInitial(name):
				name = name if name in shownTabs() else shownTabs()[0]
				dialog = dialogRef()
				if dialog is not None:
					dialog._serrebiInitialTab = name
				return feature.status._StatusFilterKey[nativeTab(name)]
			def callback(method, *arguments):
				dialog = dialogRef()
				if feature.active and dialog is not None:
					return method(dialog, *arguments)
			dialog._serrebiResolveInitialTab = resolveInitial
			dialog._serrebiLogicalTab = lambda: callback(feature.logicalTab)
			dialog._serrebiApplyTabDefaults = lambda: callback(feature.applyDefaults)
			dialog._serrebiSyncSortChoice = lambda: callback(feature.syncSort)
			dialog._serrebiConfiguredDefaults = lambda: callback(feature.configuredDefaults)
			def commitSort():
				current = dialogRef()
				pending = getattr(current, "_serrebiPendingSort", None)
				if pending:
					callback(feature.applySort, pending)
			dialog._serrebiCommitSort = commitSort
			def layout(columns):
				dialog = dialogRef()
				return contextualLayout(columns, dialog._storeVM.listVM) if feature.active and dialog else columns
			dialog._serrebiContextualLayout = layout
			def cleanup(event):
				current = dialogRef()
				if (current is not None and event is not None
						and event.GetEventObject() is current):
					feature.dialogs.discard(current)
					current._serrebiPendingSort = None
				if event is not None:
					event.Skip()
			originalInit(dialog, *args, **kwargs)
			feature.dialogs.add(dialog)
			feature.addSettingsButton(dialog, settingsPanel)
			dialog.Bind(wx.EVT_WINDOW_DESTROY, cleanup)
			def key(event):
				if feature.active and dialogRef() is not None:
					callback(feature.keyPressed, event)
				else:
					event.Skip()
			dialog.Bind(wx.EVT_CHAR_HOOK, key)

		def createControls(dialog, *args, **kwargs):
			dialog._serrebiBuildingControls = True
			try:
				feature.rebuildTabs(dialog)
				return originalControls(dialog, *args, **kwargs)
			finally:
				dialog._serrebiBuildingControls = False

		def statusKey(dialog):
			if not getattr(dialog, "_serrebiTabNames", None):
				return originalStatus.__get__(dialog, type(dialog))
			return feature.status._StatusFilterKey[nativeTab(feature.logicalTab(dialog))]

		def tabChange(dialog, event):
			if (getattr(dialog, "_serrebiBuildingTabs", False)
					or getattr(dialog, "_serrebiBuildingControls", False)):
				return
			dialog._serrebiPendingSort = None
			dialog._storeVM._serrebiFavourites = feature.logicalTab(dialog) == FAVOURITES
			dialog._storeVM._serrebiVoices = feature.logicalTab(dialog) == VOICES
			if dialog._storeVM._serrebiVoices:
				feature.loadVoices()
			result = originalTab(dialog, event)
			feature.syncSort(dialog)
			feature.refreshColumns(dialog)
			return result

		def toggle(dialog):
			originalToggle(dialog)
			if getattr(dialog._storeVM, "_serrebiFavourites", False):
				dialog.channelFilterCtrl.Append(feature.channels.Channel.EXTERNAL.displayString)
				dialog.enabledFilterCtrl.Show()
				dialog.enabledFilterCtrl.Enable()

		def title(dialog):
			key = feature.logicalTab(dialog)
			if key in _AVAILABLE_TABS:
				return "%s - %s (%s)" % (dialog.title, feature.tabLabel(key), dialog._channelFilterKey.displayString)
			return originalTitle.__get__(dialog, type(dialog))

		def label(dialog):
			key = feature.logicalTab(dialog)
			if key == FAVOURITES:
				return _("Favourite &add-ons:")
			if key == VOICES:
				# Translators: Label of the list in the Voice packs tab.
				return _("&Voice packs:")
			return originalLabel.__get__(dialog, type(dialog))

		def columnChange(dialog, event):
			entries = getattr(dialog, "_serrebiSortEntries", sortEntries(dialog._storeVM.listVM))
			index = event.GetSelection()
			if 0 <= index < len(entries):
				feature.stageSort(dialog, entries[index][0], event)

		def columnClick(control, event):
			dialog = control.GetParent()
			if not getattr(dialog, "_serrebiSortEntries", None):
				return originalColumnClick(control, event)
			index = event.GetColumn()
			fields = getattr(control, "_serrebiColumnMap", [])
			if not 0 <= index < len(fields) or fields[index] in ("source", "disabled"):
				return
			field = fields[index]
			name = field if isinstance(field, str) else field.name
			current = activeSort(dialog._storeVM.listVM)
			reverse = current == _sortKey(name, False)
			feature.stageSort(dialog, _sortKey(name, reverse), event)

		def search(dialog, event):
			vm = dialog._storeVM.listVM
			before = activeSort(vm)
			result = originalSearch(dialog, event)
			restoring = getattr(dialog, "_serrebiRestoring", False)
			if before != activeSort(vm):
				if not restoring and before not in _NATIVE_SEARCH_SORTS:
					feature.keepSort(dialog, before)
				feature.syncSort(dialog)
				feature.refreshColumns(dialog)
			# Typing applies a search per keystroke; Enter is the user asking for the result.
			if not restoring and event is not None and event.GetEventType() != wx.wxEVT_TEXT:
				feature.announceCount(dialog)
			return result

		def channelChange(dialog, event):
			result = originalChannel(dialog, event)
			feature.announceCount(dialog, reloads=True)
			return result

		def loaded(store, *args, **kwargs):
			try:
				return originalLoad(store, *args, **kwargs)
			finally:
				# A filter change while loading starts a newer load (NVDA records it
				# in _refreshAddonsThread). Only that one holds the final list.
				newest = getattr(store, "_refreshAddonsThread", None)
				if newest in (None, threading.current_thread()) 						and getattr(store, "_serrebiAnnounceCount", False):
					store._serrebiAnnounceCount = False
					wx.CallAfter(_speakCount, store.listVM)

		def rows(store):
			if getattr(store, "_serrebiVoices", False) and feature.voices is not None:
				return feature.voices.rows(store, feature.lists, feature.status, feature.channels,
					originalRows(store))
			result = originalRows(store)
			if feature.voices is not None and store._filteredStatusKey.name in ("AVAILABLE", "INCOMPATIBLE"):
				# Catalog voices are listed only on the Voice packs tab; Installed and
				# Updatable keep them, so they update like any add-on.
				result = [item for item in result if not feature.voices.isCatalogVoice(item.model)]
			return feature.favouriteRows(store, result) if getattr(store, "_serrebiFavourites", False) else result

		def makeActions(store):
			result = originalActions(store)
			selected = store.listVM.getSelection()
			for add, text in ((True, _("Add to &favourites")), (False, _("Remove from &favourites"))):
				result.append(actions.AddonActionVM(displayName=text,
					actionHandler=lambda item, add=add: feature.toggleFavourite(store, item, add),
					validCheck=lambda item, add=add: not _secure() and bool(_addonId(item))
						and ((_addonId(item) not in favouriteIds()) if add else (_addonId(item) in favouriteIds())),
					actionTarget=selected))
			native = {action.displayName: action for action in result}
			for nativeLabel, text, handlerName, check in INSTALLED_ACTIONS:
				handler = getattr(store, handlerName, None)
				if handler is None:
					continue
				result.append(actions.AddonActionVM(displayName=_(text),
					actionHandler=lambda item, handler=handler: handler(feature.installedItem(store, item)),
					validCheck=lambda item, nativeAction=native.get(_nativeText(nativeLabel)), check=check:
						feature.installedTwinValid(store, item, nativeAction, check),
					actionTarget=selected))
			return result

		try:
			from globalPlugins._addonStoreVoices import VoicePacks
			voices = VoicePacks()
			voices.patchChecksum(self.plugin)
			self.voices = voices
		except Exception:  # noqa: BLE001 - the other tabs work without it
			try:
				from logHandler import log
				log.exception("Voice packs tab unavailable")
			except ImportError:
				pass
		for owner, name, replacement in (
			(dialogClass, "__init__", init), (dialogClass, "_createFilterControls", createControls),
			(dialogClass, "_statusFilterKey", property(statusKey)),
			(dialogClass, "_titleText", property(title)), (dialogClass, "_listLabelText", property(label)),
			(dialogClass, "onListTabPageChange", tabChange), (dialogClass, "_toggleFilterControls", toggle),
			(dialogClass, "onColumnFilterChange", columnChange), (dialogClass, "onFilterTextChange", search),
			(dialogClass, "onChannelFilterChange", channelChange),
			(stores.AddonStoreVM, "_getAvailableAddonsInBG", loaded),
			(controls.AddonVirtualList, "OnColClick", columnClick),
			(stores.AddonStoreVM, "_createListItemVMs", rows), (stores.AddonStoreVM, "_makeActionsList", makeActions),
		):
			self.plugin._rememberPatch(owner, name, replacement)
		self.patchMenus(menus, actions)
		self.patchSettings(settingsPanel)

	def patchMenus(self, menus, actions):
		feature = self
		originalChannel = menus._MonoActionsContextMenu._appendUpdateChannelSubMenu
		originalBatch = menus._BatchActionsContextMenu._actions

		def channel(menu):
			store = menu._storeVM
			if not getattr(store, "_serrebiFavourites", False):
				return originalChannel(menu)
			selected = store.listVM.getSelection()
			if selected is not None and feature.installedItem(store, selected) is not None:
				submenu = menus._UpdateChannelSubMenu(store)
				menu._contextMenu.AppendSubMenu(submenu._contextMenu, _("Upd&ate channel"))

		def batch(menu):
			result = originalBatch.__get__(menu, type(menu))
			store = menu._storeVM
			native = {action.displayName: action for action in result}
			def installed(items):
				return [feature.installedItem(store, item) for item in items]
			def valid(items, nativeAction, check):
				if _secure() or (nativeAction is not None and nativeAction._validCheck(items)):
					return False
				rows = installed(items)
				return bool(rows) and all(row is not None and _canUse(row, check) for row in rows)
			for nativeLabel, text, handlerName, check in INSTALLED_BATCH_ACTIONS:
				handler = getattr(store, handlerName, None)
				if handler is None:
					continue
				result.append(actions.BatchAddonActionVM(
					displayName=_(text),
					actionHandler=lambda items, handler=handler: handler(installed(items)),
					validCheck=lambda items, nativeAction=native.get(_nativeText(nativeLabel)), check=check:
						valid(items, nativeAction, check),
					actionTarget=menu._selectedAddons,
				))
			return result

		self.plugin._rememberPatch(menus._MonoActionsContextMenu, "_appendUpdateChannelSubMenu", channel)
		self.plugin._rememberPatch(menus._BatchActionsContextMenu, "_actions", property(batch))

	def patchSettings(self, settingsPanel):
		feature = self
		originalSettings = settingsPanel.makeSettings
		originalSave = settingsPanel.onSave
		originalTerminate = self.plugin.terminate

		def settings(panel, sizer):
			originalSettings(panel, sizer)
			if _secure():
				return
			from gui import guiHelper
			helper = guiHelper.BoxSizerHelper(panel, sizer=sizer)
			panel._serrebiCustomizationDraft = {
				"tabOrder": tabOrder(), "sortOrder": _setting("sortOrder", []), "tabDefaults": tabDefaults(),
				"hiddenTabs": sorted(hiddenTabs()),
			}
			panel._serrebiCustomizationChecks = {}
			for key, label in (
				("sortOnEnter", _("Apply sorting only when &Enter is pressed")),
				("contextualColumns", _("Announce Name and the active sort &column first")),
			):
				check = helper.addItem(wx.CheckBox(panel, label=label))
				check.SetValue(bool(_setting(key, False)))
				panel._serrebiCustomizationChecks[key] = check
			button = helper.addItem(wx.Button(panel, label=_("Store &tabs and defaults...")))
			panelRef = weakref.ref(panel)
			def preferences(event):
				current = panelRef()
				if current is None:
					event.Skip()
					return
				with PreferencesDialog(current, feature, current._serrebiCustomizationDraft) as dialog:
					if dialog.ShowModal() == wx.ID_OK:
						current._serrebiCustomizationDraft = dialog.result()
			button.Bind(wx.EVT_BUTTON, preferences)

		def save(panel):
			originalSave(panel)
			if _secure() or not hasattr(panel, "_serrebiCustomizationDraft"):
				return
			section = config.conf["serrebiStore"]
			draft = panel._serrebiCustomizationDraft
			section["tabOrder"] = draft["tabOrder"]
			section["hiddenTabs"] = draft["hiddenTabs"]
			section["sortOrder"] = draft["sortOrder"]
			section["tabDefaults"] = json.dumps(draft["tabDefaults"], ensure_ascii=False)
			for key, check in panel._serrebiCustomizationChecks.items():
				section[key] = bool(check.GetValue())
			for dialog in list(feature.dialogs):
				try:
					if dialog.IsBeingDeleted():
						feature.dialogs.discard(dialog)
						continue
					feature.syncSort(dialog)
					feature.refreshColumns(dialog)
				except RuntimeError:
					# Settings may destroy Store before its panel callbacks run.
					feature.dialogs.discard(dialog)

		def terminate():
			feature.active = False
			return originalTerminate()

		self.plugin._rememberPatch(settingsPanel, "makeSettings", settings)
		self.plugin._rememberPatch(settingsPanel, "onSave", save)
		self.plugin._rememberPatch(self.plugin, "terminate", terminate)
