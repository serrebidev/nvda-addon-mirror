"""Add-on Store dates, date sorting and the Previous versions dialog.

Earlier versions and their notes come from the mirror's history/{addonid}.json,
which the mirror builds from NV Access's datastore, author release listings
and its own catalogs. The helper asks nothing of GitHub itself.
"""
import builtins
from datetime import datetime
import json
import math
import threading
from time import time
import weakref
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

_ = getattr(builtins, "_", lambda text: text)
ngettext = getattr(builtins, "ngettext", lambda single, plural, n: single if n == 1 else plural)


RELEASE_TIME_KEY = "releaseTime"
LAST_UPDATED_TIME_KEY = "lastUpdatedTime"
ORIGINAL_PUBLICATION_TIME_KEY = "originalPublicationTime"
ORIGINAL_PUBLICATION_SOURCE_KEY = "originalPublicationSource"
MODEL_RELEASE_TIME_ATTRIBUTE = "_serrebiReleaseTime"
MODEL_LAST_UPDATED_TIME_ATTRIBUTE = "_serrebiLastUpdatedTime"
MODEL_ORIGINAL_PUBLICATION_TIME_ATTRIBUTE = "_serrebiOriginalPublicationTime"
MODEL_ORIGINAL_PUBLICATION_SOURCE_ATTRIBUTE = "_serrebiOriginalPublicationSource"
ASSET_DOWNLOAD_COUNT_KEY = "assetDownloadCount"
MODEL_ASSET_DOWNLOAD_COUNT_ATTRIBUTE = "_serrebiAssetDownloadCount"
HISTORY_URL = "https://nvda.serrebiradio.com/history/{addonId}.json"
MAX_HISTORY_BYTES = 4 * 1024 * 1024
#: Dates before 2001 are a catalog's placeholder, not a release.
_REAL_DATE_MS = 978307200000


def historyURL(addonId):
	return HISTORY_URL.format(addonId=quote(str(addonId).casefold(), safe=""))


def fetchHistory(addonId):
	"""The mirror's version records, newest first; [] when it knows none."""
	request = Request(historyURL(addonId), headers={"User-Agent": "addonStoreMirror"})
	try:
		with urlopen(request, timeout=20) as response:
			body = response.read(MAX_HISTORY_BYTES + 1)
	except HTTPError as error:
		if error.code == 404:
			error.close()
			return []
		raise
	if len(body) > MAX_HISTORY_BYTES:
		raise ValueError("Version history is too large")
	data = json.loads(body.decode("utf-8"))
	return [record for record in data if isinstance(record, dict)
		and isinstance(record.get("version"), str) and record["version"].strip()] \
		if isinstance(data, list) else []


#: NVDA's addonTemplate puts readme.md at the repository root; most authors
#: write README.md. Raw file hosts are case sensitive, so try both spellings.
README_NAMES = ("README.md", "readme.md", "Readme.md", "README.MD", "README.txt", "README")
#: Gitea-style hosts, whose API serves a file from the default branch.
GITEA_HOSTS = ("git.serrebiradio.com", "codeberg.org")
MAX_README_BYTES = 1024 * 1024


def readmeURLs(model):
	"""Raw README addresses for the add-on's source repository, best guess first.

	Raw hosts need no API quota. Only GitHub and Gitea-style repositories are
	known; other sources have Homepage and Source Code instead.
	"""
	for value in (getattr(model, "sourceURL", None), getattr(model, "homepage", None)):
		if not isinstance(value, str):
			continue
		try:
			parts = urlsplit(value.strip())
		except ValueError:
			continue
		path = [part for part in parts.path.split("/") if part]
		if parts.scheme != "https" or len(path) < 2:
			continue
		owner, repo = quote(path[0], safe=""), quote(path[1].removesuffix(".git"), safe="")
		host = parts.netloc.casefold()
		if host in ("github.com", "www.github.com"):
			return ["https://raw.githubusercontent.com/%s/%s/HEAD/%s" % (owner, repo, name)
				for name in README_NAMES]
		if host in GITEA_HOSTS:
			return ["https://%s/api/v1/repos/%s/%s/raw/%s" % (host, owner, repo, name)
				for name in README_NAMES]
	return []


def fetchReadme(urls):
	"""The first README that exists, as text; None when there is none."""
	for url in urls:
		try:
			with urlopen(Request(url, headers={"User-Agent": "addonStoreMirror"}), timeout=20) as response:
				body = response.read(MAX_README_BYTES)
		except HTTPError as error:
			error.close()
			if error.code == 404:
				continue
			raise
		text = body.decode("utf-8", errors="replace").strip()
		if text:
			return text
	return None


def historyRows(model, records):
	"""(label, notes, version, download URL) per version; the model's own version is always listed."""
	current = str(getattr(model, "addonVersionName", "") or "")
	handler = getattr(model, "_addonHandlerModel", None)
	installed = str(getattr(handler, "version", "") or "")
	native = getattr(model, "changelog", None)
	records = list(records)
	if current and not any(record["version"] == current for record in records):
		records.insert(0, {"version": current, "channel": getattr(getattr(model, "channel", None), "value", ""),
			"date": 0, "changelog": native or "", "url": getattr(model, "URL", ""),
			"downloads": downloadCount(model)})
	rows = []
	for record in records:
		version = record["version"]
		parts = [version]
		channel = record.get("channel")
		if isinstance(channel, str) and channel and channel != "stable":
			parts.append(channel)
		date = record.get("date")
		if type(date) in (int, float) and math.isfinite(date) and date > _REAL_DATE_MS:
			parts.append(_formattedDate(date) or "")
		count = record.get("downloads")
		if type(count) is int and count >= 0:
			# Translators: Release file downloads of one version in the Previous versions list.
			parts.append(ngettext("{count} download", "{count} downloads", count).format(count=format(count, "n")))
		if version == installed:
			# Translators: Marks the installed version in the Previous versions list.
			parts.append(_("installed"))
		elif version == current:
			# Translators: Marks the version the store offers in the Previous versions list.
			parts.append(_("this version"))
		notes = record.get("changelog")
		if not isinstance(notes, str) or not notes.strip():
			notes = native if version == current and native else \
				_("No release notes were published for this version.")
		url = record.get("url") or (getattr(model, "URL", "") if version == current else "")
		rows.append((", ".join(part for part in parts if part), notes, version,
			url if isinstance(url, str) and url.startswith("https://") else ""))
	return rows


def _paintedState(view):
	"""What the details pane shows, or None when it cannot be told.

	The item VM compares by identity; the model is a frozen dataclass, so a
	replaced model with other values (an install, an update) differs."""
	try:
		item = view._detailsVM.listItem
		return (
			item, getattr(item, "model", None), getattr(item, "status", None),
			view._detailsVM._listVM._isLoading,
			view._detailsVM._listVM._storeVM._filteredStatusKey,
			view.Parent.addonListView.GetSelectedItemCount(),
		)
	except Exception:
		return None


def _timestamp(value):
	"""Return a valid millisecond timestamp without guessing its provenance."""
	return value if type(value) in (int, float) and math.isfinite(value) and value > 0 else None


def _normalizedSourceURL(value):
	if not isinstance(value, str):
		return ""
	return value.strip().rstrip("/").casefold()


def _provenFirstPublication(data):
	"""Accept source-backed metadata uniformly, without add-on-specific rules."""
	value = _timestamp(data.get(ORIGINAL_PUBLICATION_TIME_KEY))
	source = data.get(ORIGINAL_PUBLICATION_SOURCE_KEY)
	if value is not None and isinstance(source, str) and source.strip():
		return value, source.strip()
	return None, None


def releaseTime(model):
	"""The catalog's explicit source-publication timestamp for history labels."""
	return _timestamp(getattr(model, MODEL_RELEASE_TIME_ATTRIBUTE, None))


def publicationTime(model):
	"""The independently evidenced first-ever add-on publication time."""
	value = getattr(model, MODEL_ORIGINAL_PUBLICATION_TIME_ATTRIBUTE, None)
	if value is None:
		value = getattr(model, ORIGINAL_PUBLICATION_TIME_KEY, None)
	return _timestamp(value)


def publicationSource(model):
	"""Evidence URL(s) for :func:`publicationTime`, when supplied."""
	value = getattr(model, MODEL_ORIGINAL_PUBLICATION_SOURCE_ATTRIBUTE, None)
	if value is None:
		value = getattr(model, ORIGINAL_PUBLICATION_SOURCE_KEY, None)
	return value.strip() if isinstance(value, str) and value.strip() else None


def updatedTime(model):
	"""The native current-version catalog timestamp, or an extension fallback."""
	value = getattr(model, "submissionTime", None)
	if value is None:
		value = getattr(model, MODEL_LAST_UPDATED_TIME_ATTRIBUTE, None)
	if value is None:
		value = getattr(model, LAST_UPDATED_TIME_KEY, None)
	return _timestamp(value)


def downloadCount(model):
	count = getattr(model, MODEL_ASSET_DOWNLOAD_COUNT_ATTRIBUTE, None)
	return count if type(count) is int and count >= 0 else None


def _valueSortKey(model, readValue, descending=False, addonId=""):
	"""Known values first, with a deterministic name/id tie-breaker in both orders."""
	name = getattr(model, "displayName", "")
	name = name.casefold() if isinstance(name, str) else ""
	identity = addonId or getattr(model, "addonId", "")
	identity = str(identity).casefold()
	value = readValue(model)
	if value is None:
		return (1, 0, name, identity)
	return (0, -value if descending else value, name, identity)


def sortKey(model, descending=False, addonId=""):
	"""Last-updated ordering; unknown update times stay last in both directions."""
	return _valueSortKey(model, updatedTime, descending, addonId)


def publicationSortKey(model, descending=False, addonId=""):
	"""First-publication ordering; unknown dates stay last in both directions."""
	return _valueSortKey(model, publicationTime, descending, addonId)


def _formattedDate(value):
	value = _timestamp(value)
	if value is None:
		return None
	try:
		return datetime.fromtimestamp(value / 1000).strftime("%x")
	except (OSError, OverflowError, ValueError):
		return None


def formattedUpdate(value, *, exact=False):
	date = _formattedDate(value)
	if date is None:
		return None
	age = time() - value / 1000
	if not 0 <= age < 7 * 86400:
		return date
	if age < 60:
		label = _("Just now")
	else:
		for seconds, singular, plural in (
			(86400, _("{count} day ago"), _("{count} days ago")),
			(3600, _("{count} hour ago"), _("{count} hours ago")),
			(60, _("{count} minute ago"), _("{count} minutes ago")),
		):
			if age >= seconds:
				count = int(age // seconds)
				label = (singular if count == 1 else plural).format(count=count)
				break
	return _("{age} ({date})").format(age=label, date=date) if exact else label


def _unknownSortText(value):
	"""Identify textual absence without treating legitimate numeric zero as missing."""
	if value is None:
		return True
	if not isinstance(value, str):
		return False
	value = value.strip().casefold()
	return not value or value in {"unknown", _("Unknown").strip().casefold()}


def isSecureDesktop():
	"""Fail closed when NVDA is running in its secure-desktop mode."""
	try:
		import globalVars
		return bool(globalVars.appArgs.secure)
	except (ImportError, AttributeError):
		return True


class ChangelogFeature:
	def __init__(self, plugin):
		self.plugin = plugin
		self._generation = 0
		self._requestGeneration = 0
		self._dialogs = weakref.WeakKeyDictionary()

	def terminate(self):
		self._generation += 1
		self._requestGeneration += 1

	def enable(self):
		if isSecureDesktop():
			return
		import importlib
		modelModule = importlib.import_module("addonStore.models.addon")
		storeModule = importlib.import_module("gui.addonStoreGui.viewModels.store")
		dataManager = None
		try:
			dataManager = importlib.import_module("addonStore.dataManager")
		except ImportError:
			pass
		for name in ("_createStoreModelFromData", "_createInstalledStoreModelFromData"):
			original = getattr(modelModule, name)
			def factory(data, _original=original):
				model = _original(data)
				for key, attribute in (
					(RELEASE_TIME_KEY, MODEL_RELEASE_TIME_ATTRIBUTE),
					(LAST_UPDATED_TIME_KEY, MODEL_LAST_UPDATED_TIME_ATTRIBUTE),
				):
					value = data.get(key)
					if isinstance(value, (str, int, float)):
						object.__setattr__(model, attribute, value)
				publication, source = _provenFirstPublication(data)
				if publication is not None and source is not None:
					object.__setattr__(model, MODEL_ORIGINAL_PUBLICATION_TIME_ATTRIBUTE, publication)
					object.__setattr__(model, MODEL_ORIGINAL_PUBLICATION_SOURCE_ATTRIBUTE, source)
				count = data.get(ASSET_DOWNLOAD_COUNT_KEY)
				if type(count) is int and count >= 0:
					object.__setattr__(model, MODEL_ASSET_DOWNLOAD_COUNT_ATTRIBUTE, count)
				return model
			self.plugin._rememberPatch(modelModule, name, factory)
			if dataManager is not None and getattr(dataManager, name, None) is original:
				self.plugin._rememberPatch(dataManager, name, factory)
		base = modelModule._AddonGUIModel
		originalAsdict = base.asdict
		def asdict(model):
			data = originalAsdict(model)
			for key, attribute in (
				(RELEASE_TIME_KEY, MODEL_RELEASE_TIME_ATTRIBUTE),
				(LAST_UPDATED_TIME_KEY, MODEL_LAST_UPDATED_TIME_ATTRIBUTE),
				(ORIGINAL_PUBLICATION_TIME_KEY, MODEL_ORIGINAL_PUBLICATION_TIME_ATTRIBUTE),
				(ORIGINAL_PUBLICATION_SOURCE_KEY, MODEL_ORIGINAL_PUBLICATION_SOURCE_ATTRIBUTE),
				(ASSET_DOWNLOAD_COUNT_KEY, MODEL_ASSET_DOWNLOAD_COUNT_ATTRIBUTE),
			):
				value = getattr(model, attribute, None)
				if isinstance(value, (str, int, float)):
					data[key] = value
			return data
		self.plugin._rememberPatch(base, "asdict", asdict)
		self._patchSort(importlib)
		self._patchSortControl(importlib)
		self._patchDialogLifecycle(importlib)
		self._patchAction(storeModule)

	def _patchSort(self, importlib):
		listModule = importlib.import_module("gui.addonStoreGui.viewModels.addonList")
		cls = listModule.AddonListVM
		choices = getattr(cls, "_columnSortChoices", None)
		if not isinstance(choices, property):
			raise RuntimeError("Add-on Store sort choices are not patchable")
		publicationField = listModule.AddonListField.publicationDate
		self.plugin._rememberPatch(publicationField, "displayString", _("Last updated"))
		modelModule = importlib.import_module("addonStore.models.addon")
		storeModel = modelModule._AddonStoreModel
		self.plugin._rememberPatch(storeModel, "publicationDate", property(
			lambda model: _formattedDate(updatedTime(model)),
		))
		originalFieldText = cls._getAddonFieldText
		def fieldText(vm, item, field):
			if getattr(field, "name", None) == "publicationDate":
				return formattedUpdate(updatedTime(item.model)) or _("Unknown")
			return originalFieldText(vm, item, field)
		self.plugin._rememberPatch(cls, "_getAddonFieldText", fieldText)
		original = cls._getFilteredSortedIds
		def filtered(vm):
			dateSort = getattr(vm, "_serrebiDateSort", None)
			firstSort = getattr(vm, "_serrebiFirstPublishedSort", None)
			downloadSort = getattr(vm, "_serrebiDownloadSort", None)
			publication = getattr(getattr(vm, "_sortByModelField", None), "name", None) == "publicationDate"
			# Native ordering remains authoritative for membership, filters,
			# relevance and every known value.  Stable partitioning only moves
			# absent values after known values, even for descending sorts.
			nativeOrder = original(vm)
			# A native background refresh can replace the map during sorting.
			addons = vm._addons
			items = [addons[addonId] for addonId in nativeOrder if addonId in addons]
			if downloadSort is not None:
				return [item.Id for item in sorted(items, key=lambda item: _valueSortKey(
					item.model, downloadCount, downloadSort, item.Id,
				))]
			if dateSort is None and firstSort is None and not publication:
				field = vm._sortByModelField
				if getattr(field, "name", None) == "searchRank":
					return [item.Id for item in items]
				known = []
				unknown = []
				for item in items:
					(unknown if _unknownSortText(vm._getAddonFieldText(item, field)) else known).append(item.Id)
				return known + unknown
			if firstSort is not None:
				# First published uses only the proven first-publication time;
				# add-ons without one stay last in both directions.
				return [
					item.Id
					for item in sorted(items, key=lambda item: publicationSortKey(
						item.model, firstSort, item.Id,
					))
				]
			# submissionTime is NVDA's current-version catalog timestamp.  It is
			# shown as Last updated without claiming it is a source-code commit.
			# The former publication field and the persisted custom date sort now
			# show the same useful catalog version date.
			return [
				item.Id
				for item in sorted(items, key=lambda item: sortKey(
					item.model, vm._reverseSort if dateSort is None else dateSort, item.Id,
				))
			]
		self.plugin._rememberPatch(cls, "_getFilteredSortedIds", filtered)
		originalSetSort = cls.setSortField
		def setSortField(vm, *args, **kwargs):
			vm._serrebiDateSort = None
			vm._serrebiFirstPublishedSort = None
			vm._serrebiDownloadSort = None
			return originalSetSort(vm, *args, **kwargs)
		self.plugin._rememberPatch(cls, "setSortField", setSortField)
		def getChoices(vm):
			result = list(choices.__get__(vm, type(vm)))
			# Translators: An Add-on Store sort option using the native current-version timestamp.
			result.append(_("Last updated (ascending)"))
			# Translators: An Add-on Store sort option using the native current-version timestamp.
			result.append(_("Last updated (descending)"))
			# Translators: An Add-on Store sort option using the proven first-publication date.
			result.append(_("First published (ascending)"))
			# Translators: An Add-on Store sort option using the proven first-publication date.
			result.append(_("First published (descending)"))
			result.append(_("Release file downloads (ascending)"))
			result.append(_("Release file downloads (descending)"))
			return result
		self.plugin._rememberPatch(cls, "_columnSortChoices", property(getChoices))
		self._patchDateDetails(importlib, modelModule)

	def _patchDateDetails(self, importlib, modelModule):
		"""Show the supplied catalog version date, without an unprovable first date."""
		try:
			detailsModule = importlib.import_module("gui.addonStoreGui.controls.details")
		except ImportError:
			return
		cls = getattr(detailsModule, "AddonDetails", None)
		if cls is None or not hasattr(cls, "_refresh"):
			return
		original = cls._refresh
		storeModel = modelModule._AddonStoreModel
		def refresh(view):
			if getattr(view, "_isBeingDestroyed", False):
				return
			details = None if view._detailsVM.listItem is None else view._detailsVM.listItem.model
			append = view._appendDetailsLabelValue
			nativeTranslate = getattr(detailsModule, "pgettext", getattr(builtins, "pgettext", None))
			nativeLabel = (nativeTranslate("addonStore", "Publication date:")
				if nativeTranslate else _("Publication date:"))
			hadOverride = "_appendDetailsLabelValue" in vars(view)
			dateShown = False
			def correctedAppend(label, value):
				nonlocal dateShown
				if label == nativeLabel:
					label = _("Last updated:")
					dateShown = True
					value = formattedUpdate(updatedTime(details), exact=True) or value
				return append(label, value)
			view._appendDetailsLabelValue = correctedAppend
			try:
				original(view)
				view._serrebiPainted = _paintedState(view)
			finally:
				if hadOverride:
					view._appendDetailsLabelValue = append
				else:
					del view._appendDetailsLabelValue
			if getattr(view, "_isBeingDestroyed", False):
				return
			if not isinstance(details, storeModel):
				return
			if not dateShown:
				append(_("Last updated:"), formattedUpdate(updatedTime(details), exact=True) or _("Unknown"))
			notes = getattr(details, "changelog", None)
			if isinstance(notes, str) and notes.strip():
				preview = notes.strip().splitlines()[0].strip()
				append(_("Latest change:"), preview if len(preview) <= 240 else preview[:239] + "…")
			count = downloadCount(details)
			if count is not None:
				append(_("Release file downloads:"), format(count, "n"))
			append(_("Date meaning:"), _(
				"Date supplied by the catalog: release, submission, file modification or repository activity date, "
				"depending on the source. Some sources fall back to repository creation. "
				"It does not guarantee the exact last update or first-ever release date."
			))
		self.plugin._rememberPatch(cls, "_refresh", refresh)
		originalUpdated = getattr(cls, "_updatedListItem", None)
		if originalUpdated is None:
			return
		# NVDA's extensionPoints call this by keyword: keep NVDA's parameter name.
		def updated(view, addonDetailsVM):
			# Opening Available queues the same item to the pane four or five
			# times (selection, list reset, load end). Each rebuild of the rich
			# text costs real time on NVDA's main thread; skip unchanged ones.
			state = _paintedState(view)
			if state is not None and state == getattr(view, "_serrebiPainted", None):
				return
			return originalUpdated(view, addonDetailsVM)
		self.plugin._rememberPatch(cls, "_updatedListItem", updated)

	def _patchSortControl(self, importlib):
		"""Dispatch the appended sort choices without adding a fake enum."""
		try:
			dialogModule = importlib.import_module("gui.addonStoreGui.controls.storeDialog")
		except ImportError as e:
			raise RuntimeError("Add-on Store sort control is unavailable") from e
		cls = getattr(dialogModule, "AddonStoreDialog", None)
		if cls is None or not hasattr(cls, "onColumnFilterChange"):
			raise RuntimeError("Add-on Store sort control is not patchable")
		original = cls.onColumnFilterChange
		def onColumnFilterChange(dialog, event):
			vm = dialog._storeVM.listVM
			choiceCount = len(vm._columnSortChoices)
			selection = event.GetSelection() - (choiceCount - 6)
			if selection < 0:
				return original(dialog, event)
			oldOrder = vm._addonsFilteredOrdered
			# The native choice count differs by NVDA version (for example Rank is
			# absent on older versions), so the appended choices cannot use parity.
			reverse = bool(selection % 2)
			vm._serrebiDateSort = reverse if selection < 2 else None
			vm._serrebiFirstPublishedSort = reverse if 2 <= selection < 4 else None
			vm._serrebiDownloadSort = reverse if selection >= 4 else None
			vm._updateAddonListing()
			saveBrowsing = getattr(dialog, "_serrebiSaveBrowsing", None)
			if saveBrowsing is not None:
				saveBrowsing()
			if oldOrder != vm._addonsFilteredOrdered:
				try:
					import core
					core.callLater(delay=0, callable=vm.updated.notify)
				except ImportError:
					vm.updated.notify()
		self.plugin._rememberPatch(cls, "onColumnFilterChange", onColumnFilterChange)

	def _patchDialogLifecycle(self, importlib):
		import wx
		dialogModule = importlib.import_module("gui.addonStoreGui.controls.storeDialog")
		cls = getattr(dialogModule, "AddonStoreDialog", None)
		if cls is None or not hasattr(cls, "__init__"):
			raise RuntimeError("Add-on Store dialog lifecycle is not patchable")
		original = cls.__init__
		feature = self
		def init(dialog, *args, **kwargs):
			original(dialog, *args, **kwargs)
			vm = dialog._storeVM
			dialogRef = weakref.ref(dialog)
			dialog._serrebiChangelogAlive = True
			feature._dialogs[vm] = dialogRef
			def onDestroy(event):
				currentDialog = dialogRef()
				if currentDialog is not None and event.GetEventObject() is currentDialog:
					currentDialog._serrebiChangelogAlive = False
					feature._requestGeneration += 1
					current = feature._dialogs.get(vm)
					if current is not None and current() is currentDialog:
						del feature._dialogs[vm]
				event.Skip()
			dialog.Bind(wx.EVT_WINDOW_DESTROY, onDestroy)
		feature.plugin._rememberPatch(cls, "__init__", init)

	def _patchAction(self, storeModule):
		vmClass = storeModule.AddonStoreVM
		original = vmClass._makeActionsList
		feature = self
		def actions(vm):
			result = original(vm)
			try:
				from gui.addonStoreGui.viewModels.action import AddonActionVM
			except ImportError:
				return result
			result.append(AddonActionVM(
				# Translators: Add-on Store action listing the selected add-on's earlier
				# versions with their release notes.
				displayName=_("&Previous versions"),
				actionHandler=lambda item: feature.show(item, vm),
				validCheck=lambda item: item is not None and not isSecureDesktop(),
				actionTarget=vm.listVM.getSelection(),
			))
			result.append(AddonActionVM(
				# Translators: Add-on Store action reading the README of the selected
				# add-on's source repository, before installing it.
				displayName=_("Documen&tation"),
				actionHandler=lambda item: feature.showReadme(item),
				validCheck=lambda item: item is not None and not isSecureDesktop()
					and bool(readmeURLs(item.model)),
				actionTarget=vm.listVM.getSelection(),
			))
			return result
		self.plugin._rememberPatch(vmClass, "_makeActionsList", actions)

	def showReadme(self, item):
		import ui
		# Translators: Spoken while an add-on's README downloads.
		ui.message(_("Loading documentation."))
		model = item.model
		def work():
			try:
				text = fetchReadme(readmeURLs(model))
			except Exception:
				text = None
			import wx
			wx.CallAfter(self._showReadme, model, text)
		threading.Thread(target=work, name="serrebiReadme", daemon=True).start()

	def _showReadme(self, model, text):
		import ui
		if not text:
			# Translators: The add-on's repository has no README the helper can read.
			ui.message(_("No documentation found. Try Homepage or Source Code."))
			return
		try:
			from markdown import markdown
			html = markdown(text)
		except Exception:
			import html as escape
			html = "<pre>%s</pre>" % escape.escape(text)
		# Translators: Title of the window showing an add-on's README.
		title = _("Documentation: {name}").format(name=model.displayName)
		try:
			ui.browseableMessage(html, title, isHtml=True, copyButton=True, closeButton=True)
		except TypeError:
			# NVDA before 2025.1 has no copy or close buttons.
			ui.browseableMessage(html, title, isHtml=True)

	def show(self, item, storeVM):
		if item is None or isSecureDesktop():
			return
		dialogRef = self._dialogs.get(storeVM)
		if dialogRef is None or dialogRef() is None:
			return
		import ui
		# Translators: Spoken while the list of earlier versions downloads.
		ui.message(_("Loading previous versions."))
		self._requestGeneration += 1
		generation, requestGeneration = self._generation, self._requestGeneration
		model = item.model
		def work():
			try:
				records, error = fetchHistory(model.addonId), None
			except Exception as exc:
				records, error = [], exc
			import wx
			wx.CallAfter(self._showDialog, model, records, error, generation, requestGeneration, dialogRef)
		threading.Thread(target=work, name="serrebiPreviousVersions", daemon=True).start()

	def _showDialog(self, model, records, error, generation, requestGeneration, dialogRef):
		parent = dialogRef()
		if (generation != self._generation or requestGeneration != self._requestGeneration
				or parent is None or not getattr(parent, "_serrebiChangelogAlive", False)
				or isSecureDesktop()):
			return
		import ui
		rows = historyRows(model, records)
		if not rows:
			ui.message(_("Could not load previous versions.") if error is not None
				# Translators: The mirror has no version history for this add-on.
				else _("No previous versions are known for this add-on."))
			return
		import wx
		# Translators: Title of the dialog listing an add-on's earlier versions.
		dialog = wx.Dialog(parent, title=_("Previous versions: {name}").format(name=model.displayName))
		sizer = wx.BoxSizer(wx.VERTICAL)
		# Translators: Label of the list of an add-on's versions.
		sizer.Add(wx.StaticText(dialog, label=_("&Versions:")), 0, wx.ALL, 8)
		choice = wx.ListBox(dialog, choices=[row[0] for row in rows])
		sizer.Add(choice, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
		# Translators: Label of the release notes of the selected version.
		sizer.Add(wx.StaticText(dialog, label=_("Release &notes:")), 0, wx.ALL, 8)
		text = wx.TextCtrl(dialog, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2)
		sizer.Add(text, 2, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
		def choose(_evt=None):
			selection = choice.GetSelection()
			if selection != wx.NOT_FOUND:
				text.ChangeValue(rows[selection][1])
				text.SetInsertionPoint(0)
		def onKey(event):
			if event.GetKeyCode() != wx.WXK_ESCAPE:
				event.Skip()
			elif wx.Window.FindFocus() is text:
				choice.SetFocus()
			else:
				dialog.EndModal(wx.ID_CANCEL)
		choice.Bind(wx.EVT_LISTBOX, choose)
		dialog.Bind(wx.EVT_CHAR_HOOK, onKey)
		choice.SetSelection(0)
		choose()
		buttons = wx.BoxSizer(wx.HORIZONTAL)
		# Translators: Saves the selected version's add-on file to the download folder.
		download = wx.Button(dialog, label=_("&Download this version"))
		def onDownload(_evt):
			selection = choice.GetSelection()
			if selection == wx.NOT_FOUND:
				return
			_label, _notes, version, url = rows[selection]
			if not url:
				import ui
				# Translators: The mirror knows no file for the selected version.
				ui.message(_("No download link is known for this version."))
				return
			from ._addonStoreKeys import downloadFile, downloadName
			downloadFile(url, downloadName(model, url, version))
		download.Bind(wx.EVT_BUTTON, onDownload)
		buttons.Add(download, 0, wx.RIGHT, 8)
		close = wx.Button(dialog, wx.ID_CANCEL, label=_("&Close"))
		buttons.Add(close, 0)
		sizer.Add(buttons, 0, wx.ALL, 8)
		dialog.SetSizerAndFit(sizer)
		dialog.SetSize((750, 600))
		choice.SetFocus()
		try:
			dialog.ShowModal()
		finally:
			dialog.Destroy()
