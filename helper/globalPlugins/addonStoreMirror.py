# Serrebi Add-on Store helper.
# Points NVDA's built-in Add-on Store at the Serrebi mirror, displays the
# winning upstream source for each catalog entry, adds Tools-menu entries to
# browse the official store and the mirror side by side, lets the store list
# filter only on demand instead of every keystroke, and warns instead of
# silently dropping duplicate add-ons selected for install/update.
# Adapted from nvdacn/NVDAUpdateMirror (GPL v2).
#
# NVDA 2025.1 is the floor. Earlier releases hardcode
# addonStore.network.BASE_URL and have no [addonStore] baseServerURL setting,
# so no add-on can redirect their Add-on Store anywhere.

import builtins
from difflib import SequenceMatcher
import importlib
import os
import re
import sys
import threading
import weakref
from typing import Any
from urllib.parse import urlsplit

import wx

import addonHandler
import config
import globalPluginHandler
from logHandler import log

addonHandler.initTranslation()

MIRROR_STORE_URL = "https://nvda.serrebiradio.com"
# An empty baseServerURL means NVDA's official store.
OFFICIAL_STORE_URL = ""
STORE_BROWSE_TARGETS = {
	OFFICIAL_STORE_URL: ("Official NVDA store", "https://addonstore.nvaccess.org/"),
	f"{MIRROR_STORE_URL}/stores/bestmidi": ("BestMidi", "https://bestmidi.com/addons/"),
	f"{MIRROR_STORE_URL}/stores/ru": ("NVDA Add-ons RU", "https://nvda-addons.ru/"),
	f"{MIRROR_STORE_URL}/stores/es": ("Spanish NVDA add-ons", "https://nvda.es/"),
	f"{MIRROR_STORE_URL}/stores/github_owner": (
		"GitHub author releases", "https://github.com/topics/nvda",
	),
	f"{MIRROR_STORE_URL}/stores/forgejo_owner": (
		"Forgejo author releases", "https://git.serrebiradio.com/serrebi",
	),
	f"{MIRROR_STORE_URL}/stores/pinned": (
		"Pinned add-ons", "https://git.serrebiradio.com/serrebi/nvda-addon-mirror/src/branch/main/pinned.json",
	),
	f"{MIRROR_STORE_URL}/stores/nvda_japan": (
		"NVDA Japan", "https://github.com/nvdajp/nvdajp/releases",
	),
}
STORE_SOURCE_KEY = "storeSource"
MODEL_SOURCE_ATTRIBUTE = "_serrebiStoreSource"
SEARCH_SCOPES = ("all", "title", "author", "description", "id", "source")
_activePolicyRouter = None

confspec = {
	"originalStoreURL": "string(default='')",
	"originalStoreCaptured": "boolean(default=False)",
	"storeEnablementInitialized": "boolean(default=False)",
	"storePolicy": "string(default='mirror')",
	"customStoreURL": "string(default='')",
	"searchAsYouType": "boolean(default=True)",
}
config.conf.spec["serrebiStore"] = confspec
if "serrebiStore" not in config.conf:
	config.conf["serrebiStore"] = {}


def _getVmDisplayName(vm):
	"""Best-effort display name for an Add-on Store list item view model."""
	model = getattr(vm, "model", None)
	name = getattr(model, "displayName", None)
	if isinstance(name, str) and name.strip():
		return name.strip()
	return str(getattr(vm, "Id", "?"))


try:
	from gui.settingsDialogs import SettingsPanel as _SettingsPanelBase
except ImportError:  # pragma: no cover - only reachable outside NVDA
	_SettingsPanelBase = object


class SerrebiStoreSettingsPanel(_SettingsPanelBase):
	# Translators: The title of the Serrebi Add-on Store settings panel.
	title = _("Serrebi Add-on Store")

	@classmethod
	def open(cls, _event):
		import gui
		from gui import settingsDialogs
		popup = getattr(gui.mainFrame, "popupSettingsDialog", None) or gui.mainFrame._popupSettingsDialog
		popup(settingsDialogs.NVDASettingsDialog, cls)

	def makeSettings(self, settingsSizer):
		try:
			searchAsYouType = config.conf["serrebiStore"]["searchAsYouType"]
		except KeyError:
			searchAsYouType = True
		checkBox = wx.CheckBox(
			self,
			# Translators: A setting controlling whether the Add-on Store
			# filters the list while typing. When off, the list only
			# filters when Enter is pressed in the search field.
			label=_("&Search while typing in the Add-on Store"),
		)
		# NVDA 2026.3 removed guiHelper.BoxSizer.addItem, so the settings
		# sizer is a plain wx sizer there. Use addItem where it exists and
		# fall back to Add otherwise.
		addItem = getattr(settingsSizer, "addItem", None)
		if addItem is not None:
			self._searchAsYouTypeCheckBox = addItem(checkBox)
		else:
			settingsSizer.Add(checkBox)
			self._searchAsYouTypeCheckBox = checkBox
		self._searchAsYouTypeCheckBox.SetValue(bool(searchAsYouType))
		if not callable(getattr(wx, "Choice", None)):
			return
		add = getattr(settingsSizer, "addItem", None) or settingsSizer.Add
		add(wx.StaticText(self, label=_("&Default add-on store:")))
		self._storePolicyChoice = wx.Choice(
			self,
			# Translators: Selects the metadata store used for browsing and future update checks.
			choices=[
				_("Mirror"), _("Official NVDA store"), _("Custom HTTPS URL"),
				_("Original store"),
			],
		)
		policy = config.conf["serrebiStore"].get("storePolicy", "mirror")
		policies = {"mirror": 0, "official": 1, "custom": 2, "original": 3}
		self._storePolicyChoice.SetSelection(policies.get(policy, 0))
		add(self._storePolicyChoice)
		add(wx.StaticText(self, label=_("&Custom store HTTPS URL:")))
		self._customStoreURL = wx.TextCtrl(
			self, value=config.conf["serrebiStore"].get("customStoreURL", ""),
		)
		add(self._customStoreURL)
		add(wx.StaticText(self, label=_("&Automatic add-on updates:")))
		self._automaticUpdatesChoice = wx.Choice(
			self,
			# Translators: Selects NVDA's native automatic add-on update behavior.
			choices=[_("Notify"), _("Update automatically"), _("Disabled (manual checks)")],
		)
		updates = config.conf["addonStore"].get("automaticUpdates", "notify")
		self._automaticUpdatesChoice.SetSelection({"notify": 0, "update": 1, "disabled": 2}.get(updates, 0))
		add(self._automaticUpdatesChoice)

	def onSave(self):
		config.conf["serrebiStore"]["searchAsYouType"] = (
			self._searchAsYouTypeCheckBox.IsChecked()
		)
		if not hasattr(self, "_storePolicyChoice"):
			return
		policy = ("mirror", "official", "custom", "original")[self._storePolicyChoice.GetSelection()]
		custom = self._customStoreURL.GetValue().strip()
		config.conf["serrebiStore"]["storePolicy"] = policy
		config.conf["serrebiStore"]["customStoreURL"] = custom
		config.conf["addonStore"]["automaticUpdates"] = (
			"notify", "update", "disabled"
		)[self._automaticUpdatesChoice.GetSelection()]
		try:
			from globalPlugins._addonStorePolicy import selectedURL
			url = selectedURL(config.conf["serrebiStore"])
			config.conf["addonStore"]["baseServerURL"] = url
			if _activePolicyRouter is not None:
				_activePolicyRouter.defaultURL = url
		except ImportError:
			pass

	def isValid(self):
		if not hasattr(self, "_storePolicyChoice"):
			return True
		if self._storePolicyChoice.GetSelection() == 2:
			try:
				from globalPlugins._addonStorePolicy import validCustomURL
				valid = validCustomURL(self._customStoreURL.GetValue().strip()) is not None
			except ImportError:
				valid = False
			if not valid:
				import ui
				ui.message(_("Custom store URL must be a valid HTTPS URL."))
				self._customStoreURL.SetFocus()
				return False
		return True


_storeDialogOverlayClass = None


def _storeDialogOverlay():
	"""An IAccessible overlay that gives the Add-on Store dialog no description."""
	global _storeDialogOverlayClass
	if _storeDialogOverlayClass is None:
		from NVDAObjects.IAccessible import IAccessible

		class AddonStoreDialogEmptyDescription(IAccessible):
			def _get_description(self):
				return ""

		_storeDialogOverlayClass = AddonStoreDialogEmptyDescription
	return _storeDialogOverlayClass


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	def __init__(self):
		super().__init__()
		self._sourceSupportPatches = []
		self._discoveryGeneration = 0
		self._toolsMenuItems = []
		self._movedStoreItem = None
		self._bundleMenu = None
		self._settingsPanelRegistered = False
		self._originalURL = ""
		self._urlApplied = False
		self._changelogFeature = None
		self._policyRouter = None
		self._policyProfileSwitchRegistered = False
		try:
			import globalVars
			if globalVars.appArgs.secure:
				return
		except ImportError:
			# Standalone unit-test loaders do not provide NVDA's startup arguments.
			pass
		self._removeStaleBundleModule()
		try:
			currentURL = config.conf["addonStore"]["baseServerURL"]
		except KeyError:
			# Only reachable when compatibility was overridden: the manifest
			# requires 2025.1. Report it and change nothing, rather than patch
			# the Add-on Store GUI of an NVDA that can never use the mirror.
			log.error(
				"This NVDA has no [addonStore] baseServerURL setting, so its "
				"Add-on Store cannot be pointed at a mirror. NVDA 2025.1 or "
				"later is required.",
			)
			return
		savedURL = config.conf["serrebiStore"]["originalStoreURL"]
		self._initialCoreURL = currentURL
		# NVDA persists baseServerURL. On the next startup it may already point at
		# this mirror, so do not overwrite the remembered official/custom URL with
		# the mirror itself. Older helper builds could already have done that;
		# NVDA's empty default means "use the official store" and is safe here.
		if not config.conf["serrebiStore"].get("originalStoreCaptured", False):
			if currentURL == MIRROR_STORE_URL:
				self._originalURL = "" if savedURL == MIRROR_STORE_URL else savedURL
			else:
				self._originalURL = currentURL
			config.conf["serrebiStore"]["originalStoreURL"] = self._originalURL
			config.conf["serrebiStore"]["originalStoreCaptured"] = True
		else:
			self._originalURL = savedURL
		try:
			from globalPlugins._addonStorePolicy import selectedURL
			configuredURL = selectedURL(config.conf["serrebiStore"])
		except ImportError:
			configuredURL = MIRROR_STORE_URL
		# Install routing before changing global configuration: the initial core
		# worker must keep the same source for its hash and catalog requests.
		if not self._enableStorePolicy():
			# Do not point core's singleton data manager at a different endpoint
			# unless source-aware routing is in place.  Its existing cache otherwise
			# has no source identity and can mix catalogs.
			return
		config.conf["addonStore"]["baseServerURL"] = configuredURL
		self._urlApplied = True
		# Linda's optional store otherwise returns an empty catalog despite our URL.
		if (
			"enabled" in config.conf["addonStore"]
			and not config.conf["serrebiStore"].get("storeEnablementInitialized", False)
		):
			config.conf["addonStore"]["enabled"] = True
			config.conf["serrebiStore"]["storeEnablementInitialized"] = True
		log.info(f"Set the Add-on store mirror to: {MIRROR_STORE_URL}")
		self._enableSourceSupport()
		self._cleanInstalledAddonCache()
		self._enableStoreEnhancements()
		self._enableChangelogs()
		self._enableCustomization()
		self._enableKeys()
		self._addToolsMenuItems()
		self._registerSettingsPanel()
		self._refreshStore()

	def chooseNVDAObjectOverlayClasses(self, obj, clsList):
		# NVDA describes a dialog by reading the text of its panes, so entering
		# the Store spoke the whole details pane, often for an add-on from
		# another tab that the pane still showed while the list loaded. NVDA's
		# own settings dialog is silenced the same way (appModules/nvda.py).
		# The details stay readable by tabbing to them.
		if getattr(obj, "windowClassName", None) != "#32770" or obj.processID != os.getpid():
			return
		from NVDAObjects.IAccessible import IAccessible
		if not isinstance(obj, IAccessible):
			return
		storeDialog = sys.modules.get("gui.addonStoreGui.controls.storeDialog")
		if storeDialog is None or not any(
			isinstance(window, storeDialog.AddonStoreDialog) and window.GetHandle() == obj.windowHandle
			for window in wx.GetTopLevelWindows()
		):
			return
		import controlTypes
		if obj.role == controlTypes.Role.DIALOG:
			clsList.insert(0, _storeDialogOverlay())

	def _rememberPatch(self, owner, name, replacement):
		"""Replace an attribute and remember enough state to restore it safely."""
		original = getattr(owner, name)
		setattr(owner, name, replacement)
		self._sourceSupportPatches.append((owner, name, original, replacement))

	def _enableSourceSupport(self):
		"""Preserve mirror provenance and add it to NVDA's Add-on Store list."""
		try:
			modelModule = importlib.import_module("addonStore.models.addon")
			listControlModule = importlib.import_module(
				"gui.addonStoreGui.controls.addonList"
			)
			listViewModelModule = importlib.import_module(
				"gui.addonStoreGui.viewModels.addonList"
			)
			# dataManager imports the model factories by name, so its copies
			# (used for the per-add-on installed cache) need patching as well.
			try:
				dataManagerModule = importlib.import_module("addonStore.dataManager")
			except ImportError:
				dataManagerModule = None

			for functionName in (
				"_createStoreModelFromData",
				"_createInstalledStoreModelFromData",
			):
				original = getattr(modelModule, functionName)

				def createModel(addonData, _original=original):
					model = _original(addonData)
					source = addonData.get(STORE_SOURCE_KEY)
					if isinstance(source, str) and source.strip():
						# Store models are frozen dataclasses, so normal assignment is
						# intentionally unavailable.
						object.__setattr__(model, MODEL_SOURCE_ATTRIBUTE, source.strip())
					return model

				self._rememberPatch(modelModule, functionName, createModel)
				if getattr(dataManagerModule, functionName, None) is original:
					self._rememberPatch(dataManagerModule, functionName, createModel)

			managerClass = getattr(dataManagerModule, "_DataManager", None)
			originalFetch = getattr(managerClass, "_getLatestAddonsDataForVersion", None)
			if originalFetch is not None:

				def fetchWithVoices(manager, apiVersion, _original=originalFetch):
					# NVDA caches and update-checks what this returns, so merged voices
					# install and update like any add-on.
					return _withVoiceCatalog(manager, apiVersion, _original(manager, apiVersion))

				self._rememberPatch(managerClass, "_getLatestAddonsDataForVersion", fetchWithVoices)

			modelBase = modelModule._AddonGUIModel
			originalAsDict = modelBase.asdict

			def asdict(model):
				data = originalAsDict(model)
				source = _getModelSource(model)
				if source:
					# Preserve provenance in NVDA's per-add-on cache so installed
					# and update entries can keep displaying their source.
					data[STORE_SOURCE_KEY] = source
				_dropNullScanResults(data)
				return data

			self._rememberPatch(modelBase, "asdict", asdict)

			listControl = listControlModule.AddonVirtualList
			originalRefreshColumns = listControl._refreshColumns

			def refreshColumns(control):
				originalRefreshColumns(control)
				control.InsertColumn(
					control.GetColumnCount(),
					# Translators: The add-on catalog or release source shown in the Add-on Store.
					_("Source"),
					width=control.scaleSize(140),
				)

			self._rememberPatch(listControl, "_refreshColumns", refreshColumns)

			originalGetItemText = listControl.OnGetItemText

			def getItemText(control, itemIndex, colIndex):
				if colIndex == len(control._addonsListVM.presentedFields):
					return _getSourceAtIndex(control._addonsListVM, itemIndex)
				return originalGetItemText(control, itemIndex, colIndex)

			self._rememberPatch(listControl, "OnGetItemText", getItemText)

			originalColClick = listControl.OnColClick

			def onColClick(control, event):
				# Source is informational. Ignore its header rather than passing an
				# out-of-range field index to NVDA's built-in sorting code.
				if event.GetColumn() == len(control._addonsListVM.presentedFields):
					return
				return originalColClick(control, event)

			self._rememberPatch(listControl, "OnColClick", onColClick)

			listItemViewModel = listViewModelModule.AddonListItemVM
			searchableText = getattr(listItemViewModel, "searchableText", None)
			if isinstance(searchableText, property):
				def getSearchableText(listItem):
					text = searchableText.__get__(listItem, type(listItem))
					source = _getModelSource(listItem.model).casefold()
					return f"{text} {source}".strip()

				self._rememberPatch(
					listItemViewModel,
					"searchableText",
					property(getSearchableText, doc=searchableText.__doc__),
				)
				originalRank = getattr(listItemViewModel, "searchRank", None)
				if callable(originalRank):
					def searchRank(item, searchTerm):
						title, identifier = _nameSearchRanks(item.model, searchTerm)
						if title == 1:
							return title
						return max(originalRank(item, searchTerm), title, min(identifier, 0.99))
					self._rememberPatch(listItemViewModel, "searchRank", searchRank)
			else:
				# NVDA 2025.1 through 2025.3 have no searchableText property and
				# filter inside _getFilteredSortedIds instead.
				listViewModel = listViewModelModule.AddonListVM
				originalFilteredIds = listViewModel._getFilteredSortedIds

				def getFilteredSortedIds(viewModel):
					filteredIds = originalFilteredIds(viewModel)
					term = viewModel._filterString
					if not term:
						return filteredIds
					additionalMatches = {
						item.Id
						for item in viewModel._addons.values()
						if _matchesSearchScope(item.model, term, "source")
						or any(_nameSearchRanks(item.model, term))
					}
					if additionalMatches.issubset(filteredIds):
						return filteredIds
					savedFilter = viewModel._filterString
					try:
						viewModel._filterString = None
						allSortedIds = originalFilteredIds(viewModel)
					finally:
						viewModel._filterString = savedFilter
					included = set(filteredIds) | additionalMatches
					return [addonId for addonId in allSortedIds if addonId in included]

				self._rememberPatch(
					listViewModel,
					"_getFilteredSortedIds",
					getFilteredSortedIds,
				)
		except Exception:
			self._restoreSourceSupport()
			log.exception("Failed to add source information to the Add-on Store")
		else:
			log.info("Added source information to the Add-on Store")

	def _cleanInstalledAddonCache(self):
		"""Remove null scan results that older helper builds left in NVDA's cache."""
		try:
			from addonStore import dataManager
			from NVDAState import shouldWriteToDisk
		except ImportError:
			return
		try:
			cacheDir = getattr(dataManager.addonDataManager, "_installedAddonDataCacheDir", None)
			if cacheDir and shouldWriteToDisk():
				cleaned = _cleanCachedScanResults(cacheDir)
				if cleaned:
					log.info(f"Removed null scan results from {cleaned} cached add-on files")
		except Exception:
			log.exception("Failed to clean the installed add-on cache")

	def _restoreSourceSupport(self):
		# Compare through the owner's own __dict__ so classmethod wrappers
		# compare against the exact object that was installed.
		for owner, name, original, replacement in reversed(self._sourceSupportPatches):
			try:
				current = owner.__dict__.get(name, None)
			except AttributeError:
				current = getattr(owner, name, None)
			if current is replacement:
				setattr(owner, name, original)
		self._sourceSupportPatches.clear()

	def _refreshStore(self):
		"""Refresh through NVDA's existing manager without replacing its singleton."""
		try:
			from addonStore import dataManager

			manager = dataManager.addonDataManager
			if manager is None:
				return

			def refresh():
				# Do not join NVDA's initial worker. The source router serializes
				# metadata operations and an initial request must never block the UI.
				if dataManager.addonDataManager is manager:
					manager.getLatestCompatibleAddons()

			threading.Thread(
				target=refresh,
				name="refreshAddonStoreMirror",
				daemon=True,
			).start()
		except Exception:
			log.exception("Failed to refresh the add-on store data manager")

	def terminate(self):
		self._discoveryGeneration += 1
		if self._changelogFeature is not None:
			self._changelogFeature.terminate()
		global _activePolicyRouter
		self._restoreStorePolicy()
		self._removeToolsMenuItems()
		self._unregisterSettingsPanel()
		self._restoreSourceSupport()
		if not self._urlApplied:
			return
		config.conf["addonStore"]["baseServerURL"] = self._originalURL
		log.info(f"Restored the Add-on store URL to: {self._originalURL}")

	@property
	def _searchAsYouType(self):
		try:
			return bool(config.conf["serrebiStore"]["searchAsYouType"])
		except KeyError:
			return True

	def _enableStoreEnhancements(self):
		"""Backported store UX fixes and optional discovery actions."""
		for enable in (
			self._enableDeferredSearch,
			self._enableDuplicateInstallWarning,
			self._enableSharingAndScopedSearch,
			self._enableDiscovery,
			self._enableBrowsingPreferences,
		):
			try:
				enable()
			except Exception:
				log.exception(
					f"SerrebiRadio store mirror could not enable {enable.__name__}",
				)

	def _enableSharingAndScopedSearch(self):
		"""Add read-only actions and explicit fields without replacing core filters."""
		if _isSecureContext():
			return
		start = len(self._sourceSupportPatches)
		try:
			actions = importlib.import_module("gui.addonStoreGui.viewModels.action")
			stores = importlib.import_module("gui.addonStoreGui.viewModels.store")
			lists = importlib.import_module("gui.addonStoreGui.viewModels.addonList")
			dialogs = importlib.import_module("gui.addonStoreGui.controls.storeDialog")
			storeClass = stores.AddonStoreVM
			listClass = lists.AddonListVM
			dialogClass = dialogs.AddonStoreDialog
			originalActionsList = storeClass._makeActionsList
			originalFilteredIds = listClass._getFilteredSortedIds
			originalCreateControls = dialogClass._createFilterControls
			plugin = self

			def makeActionsList(store):
				actionList = originalActionsList(store)
				if _isSecureContext():
					return actionList
				selected = store.listVM.getSelection()
				# Translators: Copies an add-on's name, description and source/homepage link.
				shareLabel = _("&Share add-on details")
				# Translators: Copies the download URL of the selected add-on release.
				downloadLabel = _("Copy download lin&k")
				for label, getText in (
					(shareLabel, lambda model: _getShareText(model)),
					(downloadLabel, lambda model: _getSafeWebURL(getattr(model, "URL", ""))),
				):
					action = actions.AddonActionVM(
						displayName=label,
						actionHandler=lambda item, getText=getText: plugin._copyStoreText(getText(item.model)),
						validCheck=lambda item, getText=getText: (
							not _isSecureContext() and bool(getText(item.model))
						),
						actionTarget=selected,
					)
					if label == shareLabel:
						action._serrebiShareAction = True
					actionList.append(action)
				return actionList

			def getFilteredSortedIds(viewModel):
				ordered = originalFilteredIds(viewModel)
				scope = getattr(viewModel, "_serrebiSearchScope", "all")
				term = viewModel._filterString
				if scope == "all" or scope not in SEARCH_SCOPES or not (term or "").strip():
					return ordered
				# Narrow core's result using its real query and ordering. This retains
				# modern relevance ranking and the helper's source-search adapter.
				addons = viewModel._addons
				return [
					addonId for addonId in ordered
					if addonId in addons and _matchesSearchScope(addons[addonId].model, term, scope)
				]

			def createFilterControls(dialog, *args, **kwargs):
				originalCreateControls(dialog, *args, **kwargs)
				if _isSecureContext():
					return
				helper = args[0] if args else kwargs.get("filterCtrlHelper")
				if helper is None or not hasattr(helper, "addLabeledControl"):
					return
				# Translators: Search scope choice retaining the store's normal broad search.
				allText = _("All text")
				# Translators: Searches only an add-on's displayed title.
				title = _("Title")
				# Translators: Searches the installed author or catalog publisher.
				author = _("Author or publisher")
				# Translators: Searches only an add-on's description.
				description = _("Description")
				# Translators: Searches the add-on's internal manifest identifier.
				identifier = _("Add-on ID")
				# Translators: Searches the add-on's upstream catalog or release source.
				source = _("Source")
				choices = [allText, title, author, description, identifier, source]
				search = getattr(dialog, "searchFilterCtrl", None)
				sizerOf = getattr(search, "GetContainingSizer", None)
				row = sizerOf() if callable(sizerOf) else None
				if row is not None:
					# Beside the search text, in the same row. wx tabs into
					# the choice right after the text.
					# Translators: Label for the explicit field used by Add-on Store search.
					row.Add(wx.StaticText(dialog, label=_("Search &field:")),
							flag=wx.LEFT | wx.ALIGN_CENTER_VERTICAL, border=10)
					dialog._serrebiSearchScopeCtrl = wx.Choice(dialog, choices=choices)
					row.Add(dialog._serrebiSearchScopeCtrl,
							flag=wx.LEFT | wx.ALIGN_CENTER_VERTICAL, border=5)
				else:
					dialog._serrebiSearchScopeCtrl = helper.addLabeledControl(
						# Translators: Label for the explicit field used by Add-on Store search.
						labelText=_("Search &field:"),
						wxCtrlClass=wx.Choice,
						choices=choices,
					)
				dialog._serrebiSearchScopeCtrl.SetSelection(0)
				dialogRef = weakref.ref(dialog)
				def onScopeChange(evt):
					current = dialogRef()
					if current is not None:
						plugin._onSearchScopeChange(current, evt)
					else:
						evt.Skip()
				dialog._serrebiSearchScopeCtrl.Bind(
					wx.EVT_CHOICE,
					onScopeChange,
				)

			self._rememberPatch(storeClass, "_makeActionsList", makeActionsList)
			self._rememberPatch(listClass, "_getFilteredSortedIds", getFilteredSortedIds)
			self._rememberPatch(dialogClass, "_createFilterControls", createFilterControls)
		except Exception:
			# Keep provenance/deferred search patches installed before this family.
			self._restorePatchesFrom(start)
			log.exception("Failed to add sharing and scoped search to the Add-on Store")

	def _onSearchScopeChange(self, dialog, evt):
		if _isSecureContext():
			return
		index = dialog._serrebiSearchScopeCtrl.GetSelection()
		if not 0 <= index < len(SEARCH_SCOPES):
			return
		dialog._storeVM.listVM._serrebiSearchScope = SEARCH_SCOPES[index]
		# A scope choice is an explicit action: apply pending text even in
		# deferred mode. Typing still goes through the existing Enter policy.
		# Use core's text-change lifecycle (selection, relevance sort and sort
		# control synchronization). A Choice event bypasses deferred typing.
		dialog.onFilterTextChange(evt)

	def _copyStoreText(self, text):
		if _isSecureContext():
			return
		import api
		import ui

		try:
			copied = api.copyToClip(text)
		except Exception:
			copied = False
		if copied:
			# Translators: Confirmation after copying selected add-on metadata/link.
			ui.message(_("Copied to clipboard"))
		else:
			# Translators: Clipboard is unavailable; the selected text was not copied.
			ui.message(_("Could not copy to clipboard"))

	def _restorePatchesFrom(self, start):
		for owner, name, original, replacement in reversed(self._sourceSupportPatches[start:]):
			if owner.__dict__.get(name) is replacement:
				setattr(owner, name, original)
		del self._sourceSupportPatches[start:]
	def _isSecureDesktop(self):
		try:
			import globalVars
			return bool(globalVars.appArgs.secure)
		except (AttributeError, ImportError):
			return True

	def _enableDiscovery(self):
		"""Add single-item discovery actions using NVDA's native action VMs."""
		try:
			storeModule = importlib.import_module("gui.addonStoreGui.viewModels.store")
			actionModule = importlib.import_module("gui.addonStoreGui.viewModels.action")
			discovery = importlib.import_module("globalPlugins._addonStoreDiscovery")
		except ImportError:
			return
		vmClass = getattr(storeModule, "AddonStoreVM", None)
		actionClass = getattr(actionModule, "AddonActionVM", None)
		original = getattr(vmClass, "_makeActionsList", None) if vmClass else None
		if original is None or actionClass is None:
			return
		plugin = self

		class AuthorAction(actionClass):
			"""An action whose label follows NVDA's currently selected item."""
			def __init__(self, *args, **kwargs):
				self._serrebiStaticDisplayName = ""
				super().__init__(*args, **kwargs)
				self._serrebiAuthorAction = True

			@property
			def displayName(self):
				item = self.actionTarget
				model = getattr(item, "model", None)
				catalogAuthor = discovery.catalogAuthor(model)
				author = catalogAuthor or discovery.authorName(model)
				if not author:
					# Translators: Displayed when an Add-on Store entry has neither
					# author/publisher metadata nor a verified GitHub repository owner.
					author = _("Unknown author")
				elif not catalogAuthor:
					# Translators: An Add-on Store action label where the listed author
					# is inferred from the verified GitHub repository owner.
					author = _("{owner} (repository owner)").format(owner=author)
				# Ampersand is a wx menu mnemonic marker. Escape author metadata so
				# it is always spoken and displayed literally.
				author = author.replace("&", "&&")
				# Translators: Add-on Store context-menu command, followed by its
				# selected author or publisher.
				return _("More by author, {author}").format(author=author)

			@displayName.setter
			def displayName(self, value):
				self._serrebiStaticDisplayName = value

		class SimilarAction(actionClass):
			"""An action whose label follows NVDA's currently selected item."""
			def __init__(self, *args, **kwargs):
				self._serrebiStaticDisplayName = ""
				super().__init__(*args, **kwargs)
				self._serrebiSimilarAction = True

			@property
			def displayName(self):
				item = self.actionTarget
				name = discovery.displayName(getattr(item, "model", None))
				name = name.replace("&", "&&")
				# Translators: Add-on Store context-menu command, followed by its
				# selected add-on name.
				return _("More like {name}").format(name=name)

			@displayName.setter
			def displayName(self, value):
				self._serrebiStaticDisplayName = value

		def makeActionsList(storeVM):
			actions = original(storeVM)
			selected = storeVM.listVM.getSelection()
			def valid(aVM):
				return not plugin._isSecureDesktop() and aVM is not None
			actions.extend((
				AuthorAction(
					# The dynamic property supplies the selected author at popup time.
					displayName=_("More by author"),
					actionHandler=lambda aVM: plugin._showAuthorMatches(storeVM, aVM, discovery),
					validCheck=valid,
					actionTarget=selected,
				),
				SimilarAction(
					# The dynamic property supplies the selected name at popup time.
					displayName=_("More like this"),
					actionHandler=lambda aVM: plugin._showSimilarMatches(storeVM, aVM, discovery),
					validCheck=valid,
					actionTarget=selected,
				),
				actionClass(
					# Translators: Opens the installed add-on's folder in File Explorer.
					displayName=_("Open installed &folder"),
					actionHandler=plugin._openInstalledFolder,
					validCheck=lambda aVM: valid(aVM) and plugin._installedPath(aVM) is not None,
					actionTarget=selected,
				),
				actionClass(
					# Translators: Opens the selected add-on's verified GitHub repository page.
					displayName=_("Open &repository page"),
					actionHandler=lambda aVM: os.startfile(discovery.repositoryURL(aVM.model)),
					validCheck=lambda aVM: valid(aVM) and discovery.repositoryURL(aVM.model) is not None,
					actionTarget=selected,
				),
				actionClass(
					# Translators: Clones the selected add-on's verified GitHub repository to a chosen folder.
					displayName=_("Clone &repository..."),
					actionHandler=lambda aVM: plugin._cloneRepository(aVM, discovery),
					validCheck=lambda aVM: valid(aVM) and discovery.repositoryURL(aVM.model) is not None,
					actionTarget=selected,
				),
			))
			return actions

		self._rememberPatch(vmClass, "_makeActionsList", makeActionsList)
		try:
			controls = importlib.import_module("gui.addonStoreGui.controls.actions")
			contextMenuClass = controls._MonoActionsContextMenu
			originalPopulate = contextMenuClass._populateContextMenu

			def populateContextMenu(menu):
				originalPopulate(menu)
				for action, menuItem in menu._actionMenuItemMap.items():
					if getattr(action, "_serrebiAuthorAction", False) or getattr(
						action, "_serrebiSimilarAction", False,
					):
						menuItem.SetItemLabel(action.displayName)

			self._rememberPatch(contextMenuClass, "_populateContextMenu", populateContextMenu)
		except (AttributeError, ImportError):
			# Discovery remains useful on builds where NVDA changed this private
			# context-menu class; its action will use its first generated label.
			getattr(log, "debug", lambda _message: None)(
				"Could not refresh the dynamic discovery author menu label",
			)

	def _loadedItems(self, storeVM):
		"""Return live Store list items rather than copies of their models."""
		addons = getattr(getattr(storeVM, "listVM", None), "_addons", {})
		return [item for item in addons.values() if getattr(item, "model", None) is not None]

	def _loadedModels(self, storeVM):
		return [item.model for item in self._loadedItems(storeVM)]

	def _storeDialog(self, storeVM):
		"""Find the displayed Store dialog without retaining a destroyed dialog."""
		try:
			for window in wx.GetTopLevelWindows():
				if getattr(window, "_storeVM", None) is storeVM:
					return window
		except Exception:
			log.exception("Could not locate the Add-on Store window")
		return None

	def _focusDiscoveryResult(self, storeVM, model):
		"""Select a discovery result in the native Store list and focus it."""
		listVM = getattr(storeVM, "listVM", None)
		if listVM is None:
			return False
		item = next((candidate for candidate in self._loadedItems(storeVM)
			if candidate.model is model), None)
		if item is None:
			return False
		# A pending search can hide the chosen result. Clear it so the native
		# list, details pane and action menu receive its original list item VM.
		wasHidden = item.Id not in getattr(listVM, "_addonsFilteredOrdered", ())
		if wasHidden:
			listVM.applyFilter("")
			dialog = self._storeDialog(storeVM)
			filterCtrl = getattr(dialog, "searchFilterCtrl", None)
			if filterCtrl is not None:
				filterCtrl.ChangeValue("")
		# Browsing preferences can apply a source filter after the Store's own
		# search. A result must not disappear merely because it came from another
		# source, so clear that explicit filter and tell the user why.
		if item.Id not in getattr(listVM, "_addonsFilteredOrdered", ()) \
				and getattr(listVM, "_serrebiSources", None) is not None:
			listVM._serrebiSources = None
			listVM.applyFilter("")
			wasHidden = True
			self._showDiscoveryNotice(_("The source filter was cleared to show the selected add-on."))
		try:
			index = listVM._addonsFilteredOrdered.index(item.Id)
		except (AttributeError, ValueError):
			return False
		dialog = self._storeDialog(storeVM)
		listControl = getattr(dialog, "addonListView", None)
		if listControl is None:
			return False
		# applyFilter notifies the virtual list on NVDA's next main-loop tick.
		# Refresh it now before selecting a row that had been hidden, otherwise
		# wx can reject the new index while its old item count is still visible.
		if wasHidden:
			refresh = getattr(listControl, "_doRefresh", None)
			if callable(refresh):
				refresh()
		# AddonVirtualList permits multiple selections. Clear its prior rows
		# first; otherwise Enter opens the Store's batch action menu instead of
		# the selected add-on's normal single-item actions.
		getFirstSelected = getattr(listControl, "GetFirstSelected", None)
		while callable(getFirstSelected):
			selectedIndex = getFirstSelected()
			if selectedIndex < 0:
				break
			listControl.Select(selectedIndex, on=False)
		# Set the view-model selection explicitly as well as the native control.
		# This immediately updates Store details/actions even if wx coalesces a
		# selection event during the preceding deselection.
		listVM.setSelection(index)
		listControl.SetFocus()
		listControl.Select(index)
		listControl.Focus(index)
		ensureVisible = getattr(listControl, "EnsureVisible", None)
		if callable(ensureVisible):
			ensureVisible(index)
		return True

	def _showDiscoveryNotice(self, message):
		try:
			import ui
			ui.message(message)
		except Exception:
			log.exception("Could not announce Add-on Store discovery results")

	def _resultColumns(self, model, evidence, discovery):
		"""Return complete, spoken cell values for one discovery result."""
		repository = discovery.repositoryDisplay(model)
		author = discovery.catalogAuthor(model) or _("Unknown author")
		owner = repository[0] if repository else _("Unknown repository owner")
		repositoryName = "/".join(repository) if repository else _("Unknown repository")
		return (
			discovery.displayName(model),
			author,
			owner,
			repositoryName,
			self._discoveryReasonText(evidence),
		)

	def _discoveryReasonText(self, evidence):
		"""Translate symbolic discovery evidence at the UI boundary."""
		if not evidence:
			return _("No match reason available")
		if isinstance(evidence, str):
			return evidence
		parts = []
		for kind, terms in evidence:
			if kind == "authorPublisher":
				parts.append(_("Author/publisher"))
			elif kind == "repositoryOwner":
				parts.append(_("Repository owner"))
			elif kind == "title":
				parts.append(_("Title: {terms}").format(terms=", ".join(terms)))
			elif kind == "description":
				parts.append(_("Description: {terms}").format(terms=", ".join(terms)))
			elif kind == "titleDescriptionTerms":
				parts.append(_("Title or description terms: {terms}").format(
					terms=", ".join(terms),
				))
			elif kind == "score":
				parts.append(_("Score: {score}").format(score=terms))
		return "; ".join(parts) if parts else _("No match reason available")

	def _showResults(self, storeVM, title, prompt, results, discovery):
		"""Enter returns the selected result to its normal native Store UI."""
		available = [(model, evidence) for model, evidence in results
			if any(item.model is model for item in self._loadedItems(storeVM))]
		if not available:
			self._showDiscoveryNotice(_("No matching add-ons are available in the current Store list."))
			return
		picker = wx.Dialog(self._storeDialog(storeVM), title=title)
		result = None
		try:
			dip = getattr(picker, "FromDIP", lambda value: value)
			sizer = wx.BoxSizer(wx.VERTICAL)
			sizer.Add(wx.StaticText(picker, label=prompt), 0, wx.ALL, dip(8))
			sizer.Add(wx.StaticText(picker, label=_("&Results:")), 0, wx.LEFT | wx.RIGHT, dip(8))
			listCtrl = wx.ListCtrl(
				picker,
				style=wx.LC_REPORT | wx.LC_SINGLE_SEL | wx.BORDER_SUNKEN,
				name=_("Discovery results"),
			)
			columns = (
				_("Name"), _("Author/publisher"), _("Repository owner"),
				_("Repository"), _("Match reason"),
			)
			for column, label in enumerate(columns):
				listCtrl.InsertColumn(column, label, width=dip(160))
			for row, (model, evidence) in enumerate(available):
				values = self._resultColumns(model, evidence, discovery)
				listCtrl.InsertItem(row, values[0])
				for column, value in enumerate(values[1:], 1):
					listCtrl.SetItem(row, column, value)
			listCtrl.Select(0)
			listCtrl.Focus(0)
			listCtrl.SetFocus()
			listCtrl.Bind(
				wx.EVT_LIST_ITEM_ACTIVATED,
				lambda _event: picker.EndModal(wx.ID_OK),
			)
			sizer.Add(listCtrl, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, dip(8))
			buttons = picker.CreateSeparatedButtonSizer(wx.OK | wx.CANCEL)
			if buttons is not None:
				sizer.Add(buttons, 0, wx.EXPAND | wx.ALL, dip(8))
			picker.SetSizerAndFit(sizer)
			picker.SetSize((dip(920), dip(360)))
			picker.CentreOnParent()
			if picker.ShowModal() != wx.ID_OK:
				return
			selection = listCtrl.GetFirstSelected()
			if not 0 <= selection < len(available):
				return
			result = available[selection][0]
		finally:
			picker.Destroy()
		if result is not None and not self._focusDiscoveryResult(storeVM, result):
			self._showDiscoveryNotice(_("The selected add-on is no longer available in the Store list."))

	def _showAuthorMatches(self, storeVM, item, discovery):
		if self._isSecureDesktop():
			return
		matches = discovery.authorMatches(item.model, self._loadedModels(storeVM))
		if not matches:
			# Translators: Catalog metadata cannot identify the selected add-on's author.
			self._showDiscoveryNotice(_("Author identity is unavailable in the loaded catalog."))
			return
		self._showResults(
			storeVM,
			_("More by author, {author}").format(
				author=discovery.authorName(item.model) or _("Unknown author"),
			),
			_("Choose an add-on. Results are limited to the loaded catalog. "
			  "Press Enter to return to it in the Add-on Store."),
			matches,
			discovery,
		)

	def _showSimilarMatches(self, storeVM, item, discovery):
		if self._isSecureDesktop():
			return
		matches = discovery.similarMatches(item.model, self._loadedModels(storeVM))
		if not matches:
			self._showDiscoveryNotice(_("No similar add-ons in the loaded catalog."))
			return
		self._showResults(
			storeVM,
			_("More like {name}").format(name=discovery.displayName(item.model)),
			_("Choose an add-on. Results are limited to the loaded catalog. "
			  "Press Enter to return to it in the Add-on Store."),
			[(model, reasons + (("score", score),)) for model, reasons, score in matches],
			discovery,
		)

	def _installedPath(self, item):
		path = getattr(getattr(item.model, "_addonHandlerModel", None), "path", None)
		return path if isinstance(path, str) and os.path.isdir(path) else None

	def _openInstalledFolder(self, item):
		if self._isSecureDesktop():
			return
		path = self._installedPath(item)
		if path:
			os.startfile(path)

	def _cloneRepository(self, item, discovery):
		if self._isSecureDesktop():
			return
		try:
			import gui
			import ui
			parentDialog = gui.mainFrame
			picker = wx.DirDialog(parentDialog, message=_("Choose a folder for the repository clone"))
			try:
				if picker.ShowModal() != wx.ID_OK:
					return
				parent = picker.GetPath()
			finally:
				picker.Destroy()
			repository = discovery.githubRepository(discovery.repositoryURL(item.model))[1]
			destination = os.path.join(parent, repository)
			if os.path.exists(destination):
				ui.message(_("The selected repository folder already exists."))
				return
		except Exception:
			log.exception("Could not choose a repository clone destination")
			return
		generation = self._discoveryGeneration
		ui.message(_("Cloning repository."))
		def work():
			try:
				discovery.cloneRepository(discovery.repositoryURL(item.model), destination)
				message = _("Repository cloned to {path}.").format(path=destination)
			except (RuntimeError, ValueError) as error:
				message = self._cloneFailureMessage(error, discovery)
			def complete():
				if generation == self._discoveryGeneration and not self._isSecureDesktop():
					import ui
					ui.message(message)
			wx.CallAfter(complete)
		threading.Thread(target=work, name="cloneAddonRepository", daemon=True).start()

	def _cloneFailureMessage(self, error, discovery):
		"""Translate only typed clone failures; never speak subprocess text."""
		failureClass = getattr(discovery, "CloneFailure", ())
		if isinstance(error, failureClass):
			return {
				"timeout": _("Cloning the repository timed out."),
				"gitUnavailable": _("Git could not start. Ensure Git is installed."),
				"cloneFailed": _("Git could not clone the repository."),
			}.get(error.code, _("The repository could not be cloned."))
		return _("The repository could not be cloned.")
	def _enableChangelogs(self):
		"""Install the optional changelog adapter as one reversible transaction."""
		try:
			from ._addonStoreChangelogs import ChangelogFeature
		except ImportError:
			# Unit tests load this global plugin as a standalone module; NVDA
			# normally imports it in the globalPlugins package.
			try:
				from _addonStoreChangelogs import ChangelogFeature
			except ImportError:
				log.info("Changelog module unavailable")
				return
		start = len(self._sourceSupportPatches)
		feature = ChangelogFeature(self)
		try:
			feature.enable()
		except Exception:
			# Do not remove preceding feature patches when this optional adapter
			# meets a future core API it does not understand.
			for owner, name, original, replacement in reversed(self._sourceSupportPatches[start:]):
				if owner.__dict__.get(name) is replacement:
					setattr(owner, name, original)
			del self._sourceSupportPatches[start:]
			log.exception("Failed to add changelog support to the Add-on Store")
			return
		self._changelogFeature = feature
	def _enableCustomization(self):
		try:
			from ._addonStoreCustomization import CustomizationFeature
		except ImportError:
			return
		start = len(self._sourceSupportPatches)
		try:
			CustomizationFeature(self).enable(SerrebiStoreSettingsPanel)
		except Exception:
			for owner, name, original, replacement in reversed(self._sourceSupportPatches[start:]):
				if owner.__dict__.get(name) is replacement:
					setattr(owner, name, original)
			del self._sourceSupportPatches[start:]
			log.exception("Failed to add Store customization")

	def _enableKeys(self):
		try:
			from ._addonStoreKeys import KeysFeature
		except ImportError:
			return
		start = len(self._sourceSupportPatches)
		try:
			KeysFeature(self).enable(SerrebiStoreSettingsPanel)
		except Exception:
			self._restorePatchesFrom(start)
			log.exception("Failed to add Add-on Store list keys")

	def _enableBrowsingPreferences(self):
		try:
			from . import _addonStoreBrowsing
		except ImportError:
			return
		_addonStoreBrowsing.enable(self, SerrebiStoreSettingsPanel)

	def _enableStorePolicy(self):
		global _activePolicyRouter
		try:
			import globalVars
			if globalVars.appArgs.secure:
				return False
		except ImportError:
			# Unit-test loaders and older standalone contexts do not expose
			# startup arguments. Continue to the feature imports below.
			pass
		try:
			from addonStore import dataManager, network
			from addonStore.models import status
			from gui.addonStoreGui.viewModels import store
			from globalPlugins._addonStorePolicy import Router, selectedURL
			from globalPlugins._addonStoreVersions import install as installVersionPolicy
			manager = dataManager.addonDataManager
			if manager is None:
				return False
			self._policyPatchStart = len(self._sourceSupportPatches)
			router = Router(
				selectedURL(config.conf["serrebiStore"]),
				initialThread=getattr(manager, "_initialiseAvailableAddonsThread", None),
				initialURL=self._initialCoreURL,
			)
			self._policyRouter = router
			router.install(network, dataManager, store, self._rememberPatch)
			installVersionPolicy(status, dataManager, store,
				lambda owner, name, replacement: router._patch(self._rememberPatch, owner, name, replacement))
			_activePolicyRouter = router
			self._registerPolicyProfileSwitch()
			return True
		except Exception:
			self._restoreStorePolicy(rollback=True)
			log.exception("SerrebiRadio store mirror could not enable source routing")
			return False

	def _registerPolicyProfileSwitch(self):
		callback = getattr(config, "post_configProfileSwitch", None)
		if callback is not None and not self._policyProfileSwitchRegistered:
			callback.register(self._onPolicyProfileSwitch)
			self._policyProfileSwitchRegistered = True

	def _onPolicyProfileSwitch(self, **kwargs):
		try:
			import globalVars
			if globalVars.appArgs.secure:
				return
			from globalPlugins._addonStorePolicy import selectedURL
			url = selectedURL(config.conf["serrebiStore"])
			config.conf["addonStore"]["baseServerURL"] = url
			if self._policyRouter is not None:
				self._policyRouter.defaultURL = url
		except (ImportError, KeyError):
			return

	def _restoreStorePolicy(self, rollback=False):
		global _activePolicyRouter
		if self._policyProfileSwitchRegistered:
			try:
				config.post_configProfileSwitch.unregister(self._onPolicyProfileSwitch)
			except (AttributeError, KeyError):
				pass
			self._policyProfileSwitchRegistered = False
		router = self._policyRouter
		if router is not None:
			router.prepareRestore()
		if rollback and router is not None:
			for owner, name, original, replacement in reversed(self._sourceSupportPatches[:]):
				if replacement in router.owned and getattr(owner, name, None) is replacement:
					setattr(owner, name, original)
			self._sourceSupportPatches[:] = [
				patch for patch in self._sourceSupportPatches if patch[3] not in router.owned
			]
		self._policyRouter = None
		_activePolicyRouter = None

	def _enableDeferredSearch(self):
		"""Let the store list filter on demand instead of on every keystroke.

		NVDA filters on EVT_TEXT, so large lists re-filter per character. When
		the "search while typing" setting is off, per-keystroke events are
		ignored and the pending text is applied when Enter is pressed in the
		search field.
		"""
		try:
			storeDialogModule = importlib.import_module(
				"gui.addonStoreGui.controls.storeDialog",
			)
		except ImportError:
			log.debug("Add-on Store dialog module not found; deferred search unavailable")
			return
		dialogClass = getattr(storeDialogModule, "AddonStoreDialog", None)
		if dialogClass is None:
			return
		originalCreateFilterControls = getattr(
			dialogClass, "_createFilterControls", None,
		)
		originalOnFilterTextChange = getattr(
			dialogClass, "onFilterTextChange", None,
		)
		if originalCreateFilterControls is None or originalOnFilterTextChange is None:
			log.debug("Add-on Store dialog has no search filter to defer")
			return
		plugin = self

		def createFilterControls(dialog, *args, **kwargs):
			# Recent NVDA passes the sizer helper; older versions pass
			# nothing. Forward whatever is given.
			originalCreateFilterControls(dialog, *args, **kwargs)
			searchCtrl = getattr(dialog, "searchFilterCtrl", None)
			if searchCtrl is not None:
				dialogRef = weakref.ref(dialog)
				def onSearchKey(evt):
					current = dialogRef()
					if current is not None:
						plugin._onSearchCharHook(current, evt)
					else:
						evt.Skip()
				searchCtrl.Bind(
					# Windows consumes Enter during dialog navigation before a
					# plain TextCtrl receives EVT_KEY_DOWN. Catch it earlier.
					wx.EVT_CHAR_HOOK,
					onSearchKey,
				)

		def onFilterTextChange(dialog, evt):
			if evt is None:
				# Manual tab switches (Ctrl+1..9, arrow keys) call
				# onListTabPageChange(None); its stale-filter refill lands
				# here with no event. Apply it instead of crashing on
				# GetEventType -- the traceback held the closed Store
				# alive, so it could not be reopened.
				evt = wx.CommandEvent(wx.wxEVT_BUTTON)
			if not plugin._searchAsYouType and evt.GetEventType() == wx.wxEVT_TEXT:
				# Deferred mode: swallow the keystroke so the list is not
				# re-filtered; Enter in the search field applies it.
				evt.Skip()
				return None
			return originalOnFilterTextChange(dialog, evt)

		self._rememberPatch(dialogClass, "_createFilterControls", createFilterControls)
		self._rememberPatch(dialogClass, "onFilterTextChange", onFilterTextChange)

	def _onSearchCharHook(self, dialog, evt):
		if (
			evt.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER)
			and not self._searchAsYouType
		):
			# A key event is not a text event, so the onFilterTextChange
			# wrapper lets this through to NVDA's real filter. Not skipping
			# keeps Enter from activating the dialog's default button.
			dialog.onFilterTextChange(evt)
			return
		evt.Skip()

	def _enableDuplicateInstallWarning(self):
		"""Warn instead of silently dropping duplicate add-ons in a batch.

		NVDA's AddonStoreVM.getAddons logs and skips rows it cannot install,
		so selecting the same add-on twice (for example its stable and dev
		channels) silently installs only one of them. When duplicates are
		found, ask whether to install the first selected version of each
		add-on instead.
		"""
		try:
			storeModule = importlib.import_module(
				"gui.addonStoreGui.viewModels.store",
			)
		except ImportError:
			log.debug("AddonStoreVM not available; duplicate warning unavailable")
			return
		vmClass = getattr(storeModule, "AddonStoreVM", None)
		if vmClass is None:
			return
		# getAddons is a classmethod: keep the classmethod object itself so it
		# can be restored exactly.
		original = vmClass.__dict__.get("getAddons")
		if original is None:
			return

		def getAddons(cls, listItemVMs, *args, **kwargs):
			vms = list(listItemVMs)
			firstById = {}
			duplicateNames = set()
			for vm in vms:
				addonId = vm.Id
				if addonId in firstById:
					duplicateNames.add(_getVmDisplayName(vm))
				else:
					firstById[addonId] = vm
			if duplicateNames:
				if threading.current_thread() is threading.main_thread():
					import gui

					names = ", ".join(sorted(duplicateNames))
					answer = gui.messageBox(
						# Translators: Warning shown when the same add-on is
						# selected more than once for install or update, for
						# example its stable and dev channels.
						_(
							"You selected these add-ons more than once "
							"(for example the stable and dev versions of the same add-on): "
							"{names}. Only one copy of each add-on can be installed. "
							"Install the first selected version of each?",
						).format(names=names),
						# Translators: Title of the duplicate add-ons warning.
						_("Duplicate add-ons selected"),
						wx.YES_NO | wx.ICON_WARNING,
					)
					# gui.messageBox wraps wx.MessageBox, which answers wx.YES,
					# not the button id wx.ID_YES.
					if answer != wx.YES:
						return
				else:
					log.warning(
						"Duplicate add-ons in a background batch install; "
						f"keeping the first selected version of each: {sorted(duplicateNames)}",
					)
				vms = list(firstById.values())
			return original.__func__(cls, vms, *args, **kwargs)

		wrapper = classmethod(getAddons)
		setattr(vmClass, "getAddons", wrapper)
		self._sourceSupportPatches.append((vmClass, "getAddons", original, wrapper))

	def _removeStaleBundleModule(self):
		# Version 1.4.0 shipped the bundle code as globalPlugins/addonStoreBundles.py,
		# which NVDA's plugin loader mistakes for a global plugin and logs an error
		# for. It now lives in _addonStoreBundles.py (underscore-prefixed modules are
		# skipped by the loader); remove the stale file if an update left it behind.
		stale = os.path.join(os.path.dirname(__file__), "addonStoreBundles.py")
		try:
			if os.path.isfile(stale):
				os.remove(stale)
				log.info("Removed stale bundle module left by addonStoreMirror 1.4.0")
		except OSError:
			log.warning("Could not remove stale bundle module", exc_info=True)

	def _addToolsMenuItems(self):
		"""Group the store commands and settings in a submenu."""
		try:
			import gui
		except ImportError:
			return
		try:
			sysTrayIcon = gui.mainFrame.sysTrayIcon
			toolsMenu = sysTrayIcon.toolsMenu
		except AttributeError:
			log.debug("Tools menu not available; skipping store menu item")
			return
		storeMenu = wx.Menu()
		self._movedStoreItem = None
		# Use NVDA's translation for its own item, preserving its id and handler.
		regularItem = toolsMenu.FindItemById(toolsMenu.FindItem(builtins._("&Add-on store...")))
		if regularItem is not None:
			position = list(toolsMenu.GetMenuItems()).index(regularItem)
			toolsMenu.Remove(regularItem)
			storeMenu.Append(regularItem)
			self._movedStoreItem = (storeMenu, regularItem, position)
		# Translators: Opens NVDA's official Add-on Store.
		officialItem = storeMenu.Append(
			wx.ID_ANY, _("&Official NVDA store..."),
		)
		sysTrayIcon.Bind(wx.EVT_MENU, self._onBrowseOfficialStore, officialItem)
		for url, (name, _website) in STORE_BROWSE_TARGETS.items():
			if url == OFFICIAL_STORE_URL:
				continue
			item = storeMenu.Append(wx.ID_ANY, _("{store}...").format(store=_(name)))
			sysTrayIcon.Bind(wx.EVT_MENU, lambda evt, url=url: self._browseStore(url), item)
		storeMenu.AppendSeparator()
		# Translators: Opens the Serrebi Add-on Store settings panel.
		settingsItem = storeMenu.Append(wx.ID_ANY, _("Store settin&gs..."))
		sysTrayIcon.Bind(wx.EVT_MENU, SerrebiStoreSettingsPanel.open, settingsItem)
		# Translators: Tools submenu containing the stores and their settings.
		self._toolsMenuItems = [toolsMenu.AppendSubMenu(storeMenu, _("&Add-on Store"))]
		self._addBundleMenuItems(toolsMenu, sysTrayIcon)
		log.info("Grouped Add-on Store items in the Tools menu")

	def _addBundleMenuItems(self, toolsMenu, sysTrayIcon):
		"""Add the Add-on bundles submenu (export/import) to the Tools menu."""
		bundleMenu = wx.Menu()
		# Translators: Tools menu item exporting installed add-ons as a bundle file.
		exportItem = bundleMenu.Append(
			wx.ID_ANY, _("Export installed add-ons as bundle..."),
		)
		sysTrayIcon.Bind(wx.EVT_MENU, self._onExportBundle, exportItem)
		# Translators: Tools menu item installing add-ons from a bundle file.
		importItem = bundleMenu.Append(
			wx.ID_ANY, _("Install add-ons from bundle file..."),
		)
		sysTrayIcon.Bind(wx.EVT_MENU, self._onImportBundle, importItem)
		# Translators: Tools submenu for add-on bundle export/import.
		subMenuItem = toolsMenu.AppendSubMenu(bundleMenu, _("Add-on bundles..."))
		self._toolsMenuItems.append(subMenuItem)
		self._bundleMenu = bundleMenu

	def _onExportBundle(self, evt):
		try:
			from . import _addonStoreBundles as addonStoreBundles
			import addonHandler
			import gui
		except ImportError:
			return
		installed = addonStoreBundles.getInstalledAddons(addonHandler)
		if not installed:
			wx.MessageBox(
				# Translators: Shown when exporting a bundle with no add-ons installed.
				_("There are no installed add-ons to export."),
				_("Export add-on bundle"),
				wx.OK | wx.ICON_INFORMATION,
			)
			return
		dialog = addonStoreBundles.ExportBundleDialog(gui.mainFrame, installed)
		try:
			dialog.ShowModal()
		finally:
			dialog.Destroy()

	def _onImportBundle(self, evt):
		try:
			from . import _addonStoreBundles as addonStoreBundles
			import addonHandler
			import gui
		except ImportError:
			return
		# Translators: File dialog title and filter for opening a bundle.
		wildcard = _("NVDA add-on bundle (*%s)|*%s") % (
			addonStoreBundles.BUNDLE_EXTENSION, addonStoreBundles.BUNDLE_EXTENSION,
		)
		with wx.FileDialog(
			gui.mainFrame, _("Choose an add-on bundle"), wildcard=wildcard,
			style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
		) as fileDialog:
			if fileDialog.ShowModal() != wx.ID_OK:
				return
			path = fileDialog.GetPath()
		try:
			bundle = addonStoreBundles.loadBundleFile(path)
		except addonStoreBundles.BundleError as e:
			wx.MessageBox(str(e), _("Install from add-on bundle"), wx.OK | wx.ICON_ERROR)
			return
		try:
			catalogMap = addonStoreBundles.runPumped(addonStoreBundles.fetchCatalogMap)
		except Exception:
			log.warning("Could not fetch the mirror catalog for bundle import", exc_info=True)
			catalogMap = {}
		installedMap = {
			item["addonId"]: item
			for item in addonStoreBundles.getInstalledAddons(addonHandler)
		}
		dialog = addonStoreBundles.ImportBundleDialog(gui.mainFrame, bundle, catalogMap, installedMap)
		try:
			dialog.ShowModal()
		finally:
			dialog.Destroy()

	def _removeToolsMenuItems(self):
		if not self._toolsMenuItems:
			return
		try:
			import gui

			toolsMenu = gui.mainFrame.sysTrayIcon.toolsMenu
		except (ImportError, AttributeError):
			self._toolsMenuItems = []
			self._bundleMenu = None
			self._movedStoreItem = None
			return
		if self._movedStoreItem is not None:
			storeMenu, regularItem, position = self._movedStoreItem
			storeMenu.Remove(regularItem)
			toolsMenu.Insert(position, regularItem)
			self._movedStoreItem = None
		for item in self._toolsMenuItems:
			toolsMenu.DestroyItem(item)
		self._toolsMenuItems = []
		self._bundleMenu = None

	def _registerSettingsPanel(self):
		try:
			import gui.settingsDialogs
		except ImportError:
			return
		panelClasses = gui.settingsDialogs.NVDASettingsDialog.categoryClasses
		if SerrebiStoreSettingsPanel not in panelClasses:
			panelClasses.append(SerrebiStoreSettingsPanel)
			self._settingsPanelRegistered = True

	def _unregisterSettingsPanel(self):
		if not self._settingsPanelRegistered:
			return
		try:
			import gui.settingsDialogs

			gui.settingsDialogs.NVDASettingsDialog.categoryClasses.remove(
				SerrebiStoreSettingsPanel,
			)
		except (ImportError, ValueError):
			pass
		self._settingsPanelRegistered = False

	def _onBrowseOfficialStore(self, evt):
		self._browseStore(OFFICIAL_STORE_URL)

	def _storeWebsite(self, url):
		if url == MIRROR_STORE_URL:
			return f"{MIRROR_STORE_URL}/store.html"
		return STORE_BROWSE_TARGETS.get(url, ("", ""))[1]

	def _browseStore(self, url):
		# An empty baseServerURL is NVDA's official store. Restore the selected
		# default, which may be the mirror, original, or a custom HTTPS source.
		try:
			from globalPlugins._addonStorePolicy import selectedURL
			restoreURL = selectedURL(config.conf["serrebiStore"])
		except ImportError:
			restoreURL = MIRROR_STORE_URL
		self._openStore(url, restoreURL=restoreURL)

	def _openStore(self, url, restoreURL):
		"""Open the Add-on Store at the given URL.

		When restoreURL is given, the configured URL is switched back and the
		data manager refreshed when the dialog closes.
		"""
		import gui
		from gui import SettingsDialog
		from gui.addonStoreGui import AddonStoreDialog
		from gui.addonStoreGui.viewModels.store import AddonStoreVM

		for win in wx.GetTopLevelWindows():
			if isinstance(win, AddonStoreDialog):
				win.Raise()
				win.SetFocus()
				if getattr(win, "_serrebiStoreKey", url) != url:
					import ui
					ui.message(_("Close the current Add-on Store before opening another store."))
				return
		previousURL = config.conf["addonStore"]["baseServerURL"]
		config.conf["addonStore"]["baseServerURL"] = url
		policyRouter = getattr(self, "_policyRouter", None)
		try:
			if policyRouter is None:
				storeVM = AddonStoreVM()
			else:
				with policyRouter.source(url):
					storeVM = AddonStoreVM()
			storeVM.refresh()
			prePopup = getattr(gui.mainFrame, "prePopup", None)
			if prePopup is not None:
				prePopup()
			try:
				if url in STORE_BROWSE_TARGETS and url != OFFICIAL_STORE_URL:
					from addonStore.models.status import _StatusFilterKey
					dialog = AddonStoreDialog(gui.mainFrame, storeVM, openToTab=_StatusFilterKey.AVAILABLE)
				else:
					dialog = AddonStoreDialog(gui.mainFrame, storeVM)
			except SettingsDialog.MultiInstanceErrorWithDialog as error:
				config.conf["addonStore"]["baseServerURL"] = previousURL
				error.dialog.SetFocus()
				return
			if restoreURL is not None:
				# Not EVT_CLOSE: NVDA's Close button destroys the dialog
				# directly (SettingsDialog.onClose -> DestroyLater) without
				# one, so only the destroy event is seen on every way out.
				dialog.Bind(wx.EVT_WINDOW_DESTROY, self._makeCloseRestorer(dialog, restoreURL))
			if url in STORE_BROWSE_TARGETS and hasattr(dialog, "SetTitle"):
				name, _website = STORE_BROWSE_TARGETS[url]
				dialog.SetTitle(_("{store} Add-on Store").format(store=_(name))
					if url != OFFICIAL_STORE_URL else _("Official NVDA Add-on Store"))
			dialog.Show()
			if policyRouter is not None:
				# The dialog VM has captured its temporary source. Restore the
				# process default now so other views and update checks stay scoped.
				config.conf["addonStore"]["baseServerURL"] = policyRouter.defaultURL
		except Exception:
			config.conf["addonStore"]["baseServerURL"] = previousURL
			log.exception("Failed to open the Add-on Store")
			return
		finally:
			postPopup = getattr(gui.mainFrame, "postPopup", None)
			if postPopup is not None:
				postPopup()

	def _makeCloseRestorer(self, dialog, restoreURL):
		dialogRef = weakref.ref(dialog)
		def onDestroy(evt):
			# Destroy events from child controls reach the dialog too.
			current = dialogRef()
			if current is not None and evt.GetEventObject() is current:
				router = getattr(self, "_policyRouter", None)
				config.conf["addonStore"]["baseServerURL"] = (
					router.defaultURL if router is not None else restoreURL
				)
				self._refreshStore()
			evt.Skip()

		return onDestroy


def _withVoiceCatalog(manager, apiVersion, data):
	"""Append the mirror's voice rows to a catalog NVDA fetched from the mirror.

	Voices live in voices/{apiVersion}.json, not the main catalog, so NVDA
	without this helper never lists them under Available add-ons. Asked only
	after NVDA's own fetch succeeded; any failure keeps NVDA's catalog as is.
	"""
	if not data:
		return data
	try:
		network = importlib.import_module("addonStore.network")
		url = network._getAddonStoreURL(manager._preferredChannel, manager._lang, apiVersion)
		if not url.startswith(MIRROR_STORE_URL + "/"):
			return data
		from globalPlugins._addonStoreVoices import fetchVoiceCatalog, mergeVoiceCatalog
		return mergeVoiceCatalog(data, fetchVoiceCatalog(MIRROR_STORE_URL, apiVersion))
	except Exception:
		log.warning("Voice packs could not be added to the Add-on Store catalog", exc_info=True)
		return data


def _getModelSource(model):
	source = getattr(model, MODEL_SOURCE_ATTRIBUTE, "")
	return source if isinstance(source, str) else ""


def _dropNullScanResults(data) -> bool:
	"""Remove an explicit "scanResults": None. -> whether one was removed.

	Mirror rows the official store never scanned carry no scan results, so the
	model holds None and NVDA's asdict() caches it as JSON null. NVDA's
	VirusTotalScanResults.fromDict reads a missing key as "not scanned" but
	raises on null, logging "Malformed add-on scan results" on every load.
	"""
	if isinstance(data, dict) and "scanResults" in data and data["scanResults"] is None:
		del data["scanResults"]
		return True
	return False


def _cleanCachedScanResults(cacheDir) -> int:
	"""Strip null scan results from NVDA's per-add-on cache files (<addonId>.json)
	written before the asdict fix. -> number of files rewritten."""
	import glob
	import json

	cleaned = 0
	for path in glob.glob(os.path.join(cacheDir, "*.json")):
		try:
			with open(path, "r", encoding="utf-8") as f:
				data = json.load(f)
			if not _dropNullScanResults(data):
				continue
			tmp = path + ".tmp"
			with open(tmp, "w", encoding="utf-8") as f:
				json.dump(data, f, ensure_ascii=False)
			os.replace(tmp, path)
			cleaned += 1
		except (OSError, ValueError):
			# Unreadable entries are NVDA's to report; leave them as they are.
			continue
	return cleaned


def _isSecureContext() -> bool:
	try:
		import globalVars
		return bool(globalVars.appArgs.secure)
	except (ImportError, AttributeError):
		return True


def _getSafeWebURL(value: Any) -> str:
	"""Return an uncredentialed HTTP(S) URL, or empty text for unusable metadata."""
	if not isinstance(value, str) or any(char.isspace() or not char.isprintable() for char in value):
		return ""
	try:
		parsed = urlsplit(value)
		if parsed.scheme not in ("https", "http") or not parsed.hostname:
			return ""
		if parsed.username is not None or parsed.password is not None or "\\" in value:
			return ""
		# Accessing port validates an explicit port's range and spelling.
		parsed.port
	except ValueError:
		return ""
	return value


def _getShareText(model: Any) -> str:
	parts = []
	for field in ("displayName", "description"):
		value = getattr(model, field, "")
		if isinstance(value, str) and value.strip():
			parts.append(value.strip())
	url = _getSafeWebURL(getattr(model, "sourceURL", ""))
	if not url:
		url = _getSafeWebURL(getattr(model, "homepage", ""))
	if url:
		parts.append(url)
	return "\n\n".join(parts)


_NAME_SEPARATORS = re.compile(r"[\s_-]+")


def _nameSearchRank(value: Any, term: str) -> float:
	if not isinstance(value, str) or not value or not term:
		return 0
	text = value.casefold()
	if term in text:
		return 1
	query = _NAME_SEPARATORS.sub("", term)
	name = _NAME_SEPARATORS.sub("", text)
	if query and query in name:
		return 0.98
	# Permit a small typo near the end of a long name without expanding short queries.
	if len(query) >= 8 and query[:3] == name[:3] and abs(len(query) - len(name)) <= 1:
		if SequenceMatcher(None, query, name).ratio() >= 0.875:
			return 0.875
	return 0


def _nameSearchRanks(model: Any, term: str) -> tuple[float, float]:
	term = term.strip().casefold()
	return (
		_nameSearchRank(getattr(model, "displayName", ""), term),
		_nameSearchRank(getattr(model, "addonId", ""), term),
	)


def _matchesSearchScope(model: Any, term: str, scope: str) -> bool:
	term = term.strip().casefold()
	if not term:
		return False
	if scope in ("title", "id"):
		return bool(_nameSearchRank(getattr(model, "displayName" if scope == "title" else "addonId", ""), term))
	fields = {
		"author": ("author", "publisher"),
		"description": ("description",),
	}
	if scope == "source":
		return term in _getModelSource(model).casefold()
	return any(
		term in value.casefold()
		for field in fields.get(scope, ())
		if isinstance(value := getattr(model, field, ""), str)
	)


def _getSourceAtIndex(listViewModel, index):
	"""Return provenance for a row across both old and current NVDA list VMs."""
	try:
		getAddon = getattr(listViewModel, "getAddonAtIndex", None)
		if getAddon is not None:
			return _getModelSource(getAddon(index).model)
		addonId = listViewModel._addonsFilteredOrdered[index]
		return _getModelSource(listViewModel._addons[addonId].model)
	except (AssertionError, IndexError, KeyError):
		# A background refresh can replace the model between wx requesting a
		# virtual row and requesting its column text.
		return ""
