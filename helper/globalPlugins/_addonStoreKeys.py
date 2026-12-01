"""Add-on list keys and store box visibility.

Everything here is off, or shown, until the user changes it in the settings:
- 1 to 0 and minus read one detail of the selected add-on (as Add-on store Filter).
- Left and Right Arrow switch tabs without leaving the list.
- Ctrl+Shift+Space starts column review, using arrows to read cells.
- F1 to F7 and Alt+1 to Alt+3 act on the selection (as the NVDA.RU Store).
- The sort, filter, search and details boxes can be hidden, from the settings
  or from the add-on list's context menu.
"""
import builtins
import importlib
import os
import re
import threading
import time
import weakref
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen

import config
import wx

_ = getattr(builtins, "_", lambda text: text)
_SPEC = {
	"detailKeys": "boolean(default=False)",
	"arrowTabs": "boolean(default=False)",
	"wrapTabs": "boolean(default=False)",
	"functionKeys": "boolean(default=False)",
	"downloadFolder": "string(default='')",
	"hiddenBoxes": "string_list(default=list())",
	"boxMenu": "boolean(default=False)",
}
BOXES = ("sort", "channel", "enabled", "incompatible", "search", "description", "otherDetails")
#: Windows virtual-key codes: the same physical keys on every keyboard layout.
_VK_MINUS = 0xBD
_VK_DIGITS = {0x30 + digit: (digit - 1) % 10 for digit in range(10)}
#: Presses this close together count as one double or triple press, as NVDA's own.
_REPEAT_SECONDS = 0.5
_ILLEGAL_FILE_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _boxLabels():
	return {
		# Translators: A box of the Add-on Store window that can be hidden.
		"sort": _("Sort by column"),
		# Translators: A box of the Add-on Store window that can be hidden.
		"channel": _("Channel"),
		# Translators: A box of the Add-on Store window that can be hidden.
		"enabled": _("Enabled/disabled"),
		# Translators: A box of the Add-on Store window that can be hidden.
		"incompatible": _("Include incompatible add-ons"),
		# Translators: A box of the Add-on Store window that can be hidden.
		"search": _("Search"),
		# Translators: A box of the Add-on Store window that can be hidden.
		"description": _("Description"),
		# Translators: A box of the Add-on Store window that can be hidden.
		"otherDetails": _("Other details"),
	}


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


def _enabled(name):
	return _setting(name, False) is True and not _secure()


def hiddenBoxes():
	value = _setting("hiddenBoxes", [])
	return {box for box in value if box in BOXES} if isinstance(value, (list, tuple)) else set()


def downloadFolder():
	folder = _setting("downloadFolder", "")
	if isinstance(folder, str) and folder.strip():
		return os.path.expandvars(folder.strip())
	return os.path.join(os.path.expanduser("~"), "Downloads")


def _webURL(value):
	if not isinstance(value, str):
		return ""
	value = value.strip()
	parts = urlsplit(value)
	return value if parts.scheme in ("https", "http") and parts.netloc else ""


def downloadName(model, url=None, version=None):
	"""The release's own file name, or NVDA's {addonId}-{version} when it has none."""
	url = getattr(model, "URL", "") if url is None else url
	version = getattr(model, "addonVersionName", "") if version is None else version
	name = unquote(os.path.basename(urlsplit(_webURL(url)).path))
	if not name.casefold().endswith(".nvda-addon"):
		name = "%s-%s.nvda-addon" % (getattr(model, "addonId", "addon"), version)
	return _ILLEGAL_FILE_CHARS.sub("-", name).strip(" .") or "addon.nvda-addon"


def downloadFile(url, name):
	"""Save one add-on file to the download folder in the background, saying how it went.

	Only ever started by the user, one file per request.
	"""
	import ui
	url = _webURL(url)
	if not url:
		ui.message(_("No link"))
		return
	folder = downloadFolder()
	# Translators: Spoken when a download of an add-on file starts.
	ui.message(_("Downloading {name}").format(name=name))
	def work():
		path = os.path.join(folder, name)
		partial = path + ".part"
		try:
			os.makedirs(folder, exist_ok=True)
			request = Request(url, headers={"User-Agent": "addonStoreMirror"})
			with urlopen(request, timeout=60) as response, open(partial, "wb") as out:
				while chunk := response.read(256 * 1024):
					out.write(chunk)
			os.replace(partial, path)
			# Translators: Spoken when a download of an add-on file finished.
			message = _("Downloaded {name}").format(name=name)
		except Exception:
			try:
				os.remove(partial)
			except OSError:
				pass
			# Translators: Spoken when a download of an add-on file failed.
			message = _("Could not download {name}").format(name=name)
		wx.CallAfter(ui.message, message)
	threading.Thread(target=work, name="serrebiStoreDownload", daemon=True).start()


def _native(text):
	translate = getattr(builtins, "pgettext", None)
	return translate("addonStore", text) if callable(translate) else text


def _version(numbers):
	if not isinstance(numbers, tuple) or len(numbers) != 3:
		return ""
	try:
		from buildVersion import formatVersionForGUI
		return formatVersionForGUI(*numbers)
	except (ImportError, TypeError, ValueError):
		return ".".join(str(part) for part in numbers)


def details(dialog):
	"""The ten detail keys' (label, value) pairs, then Other Details."""
	store = dialog._storeVM
	item = store.listVM.getSelection()
	model = item.model
	installed = getattr(model, "_addonHandlerModel", None)
	installedVersion = getattr(installed, "version", "") or ""
	tab = store._filteredStatusKey.name
	if tab == "UPDATE":
		version = (_("Installed version"), "%s, %s %s" % (installedVersion, _("Available version"),
			model.addonVersionName))
	elif tab == "AVAILABLE":
		version = (_("Available version"), model.addonVersionName)
	else:
		version = (_("Installed version"), installedVersion or model.addonVersionName)
	author = getattr(model, "author", None)
	installDate = getattr(model, "installDate", None) or getattr(installed, "installDate", None)
	if hasattr(installDate, "strftime"):
		installDate = installDate.strftime("%x")
	from ._addonStoreChangelogs import formattedUpdate, updatedTime
	status = getattr(item, "status", None)
	other = getattr(getattr(dialog, "addonDetailsView", None), "otherDetailsTextCtrl", None)
	return [
		(_("Name"), model.displayName),
		(_("Description"), model.description),
		(_("Status"), getattr(status, "displayString", "")),
		version,
		(_("Channel"), getattr(model.channel, "displayString", "")),
		(_("Author"), author) if author else (_("Publisher"), getattr(model, "publisher", "")),
		(_("Last updated"), formattedUpdate(updatedTime(model), exact=True) or ""),
		(_("Install date"), installDate if isinstance(installDate, str) else ""),
		(_("Minimum NVDA version"), _version(getattr(model, "minimumNVDAVersion", None))),
		(_("Last tested NVDA version"), _version(getattr(model, "lastTestedNVDAVersion", None))),
		(_("Other details"), other.GetValue() if other else ""),
	]


def _say(label, value):
	import ui
	# Translators: Spoken for a detail the selected add-on does not have.
	ui.message("%s. %s" % (label, value if value else _("none")))


def _copy(text):
	import api
	import ui
	try:
		copied = bool(text) and api.copyToClip(text)
	except Exception:
		copied = False
	ui.message(_("Copied to clipboard") if copied else _("Could not copy to clipboard"))


def _open(url):
	import ui
	url = _webURL(url)
	if not url:
		# Translators: The selected add-on has no web address for this key.
		ui.message(_("No link"))
		return
	os.startfile(url)


class KeysFeature:
	def __init__(self, plugin):
		self.plugin = plugin
		self.dialogs = weakref.WeakSet()
		self.active = True
		self._lastKey = None
		self._lastTime = 0.0
		self._count = 0

	def presses(self, key):
		"""1 for a single press, 2 for a quick double press, and so on."""
		now = time.monotonic()
		if key == self._lastKey and now - self._lastTime <= _REPEAT_SECONDS:
			self._count += 1
		else:
			self._count = 1
		self._lastKey, self._lastTime = key, now
		return self._count

	# ---- boxes ------------------------------------------------------------

	def applyBoxes(self, dialog):
		hidden = hiddenBoxes()
		for box, control in (
			("sort", getattr(dialog, "columnFilterCtrl", None)),
			("channel", getattr(dialog, "channelFilterCtrl", None)),
			# NVDA shows these only on some tabs, and enables only the shown one.
			("enabled", getattr(dialog, "enabledFilterCtrl", None)),
			("incompatible", getattr(dialog, "includeIncompatibleCtrl", None)),
		):
			if control:
				native = box not in ("enabled", "incompatible") or control.IsEnabled()
				control.Show(native and box not in hidden)
		search = getattr(dialog, "searchFilterCtrl", None)
		if search:
			sizer = search.GetContainingSizer()
			if sizer is not None:
				sizer.ShowItems("search" not in hidden)
			scope = getattr(dialog, "_serrebiSearchScopeCtrl", None)
			if scope:
				scope.Show("search" not in hidden)
		self.applyDetails(getattr(dialog, "addonDetailsView", None))
		dialog.Layout()

	def applyDetails(self, view):
		if not view:
			return
		hidden = hiddenBoxes()
		if "description" in hidden:
			view.descriptionTextCtrl.Hide()
		if "otherDetails" in hidden:
			view.otherDetailsLabel.Hide()
			view.otherDetailsTextCtrl.Hide()
		view.Layout()

	def setBoxes(self, hidden):
		config.conf["serrebiStore"]["hiddenBoxes"] = [box for box in BOXES if box in hidden]
		for dialog in list(self.dialogs):
			try:
				if dialog.IsBeingDeleted():
					continue
				if "search" in hidden and dialog.searchFilterCtrl.GetValue():
					# A hidden search must not keep filtering the list.
					dialog.searchFilterCtrl.ChangeValue("")
					dialog.onFilterTextChange(wx.CommandEvent(wx.wxEVT_BUTTON))
				view = getattr(dialog, "addonDetailsView", None)
				if view:
					# NVDA's own refresh shows what it shows; the patch hides the rest.
					view._refresh()
				self.applyBoxes(dialog)
			except RuntimeError:
				continue

	def toggleBox(self, dialog, box):
		hidden = hiddenBoxes()
		hidden.symmetric_difference_update({box})
		self.setBoxes(hidden)
		import ui
		label = _boxLabels()[box]
		# Translators: Spoken after hiding or showing a box of the Add-on Store window.
		ui.message((_("{box} hidden") if box in hidden else _("{box} shown")).format(box=label))
		dialog.addonListView.SetFocus()

	def appendBoxMenu(self, menu):
		dialog = self.dialogFor(menu._storeVM)
		if dialog is None:
			return
		contextMenu = menu._contextMenu
		contextMenu.AppendSeparator()
		dialogRef = weakref.ref(dialog)
		# Translators: Starts keyboard review of individual cells in the add-on list.
		item = contextMenu.Append(wx.ID_ANY, _("Review &columns"))
		def review(event):
			current = dialogRef()
			if current is not None:
				current.addonListView.SetFocus()
				self.startColumnReview(current)
		contextMenu.Bind(wx.EVT_MENU, review, source=item)
		if not _enabled("boxMenu"):
			return
		hidden = hiddenBoxes()
		for box, label in _boxLabels().items():
			# Translators: A context-menu check item; checked means the box is shown.
			item = contextMenu.AppendCheckItem(wx.ID_ANY, _("Show {box}").format(box=label))
			item.Check(box not in hidden)
			contextMenu.Bind(wx.EVT_MENU, lambda event, box=box: (
				self.toggleBox(current, box) if (current := dialogRef()) is not None else None
			), source=item)
		# Translators: A context-menu check item for Left and Right Arrow tab switching.
		item = contextMenu.AppendCheckItem(wx.ID_ANY, _("&Wrap around tabs"))
		item.Check(_setting("wrapTabs", False) is True)
		def wrap(event):
			config.conf["serrebiStore"]["wrapTabs"] = event.IsChecked()
		contextMenu.Bind(wx.EVT_MENU, wrap, source=item)

	def dialogFor(self, storeVM):
		for dialog in list(self.dialogs):
			try:
				if dialog._storeVM is storeVM and not dialog.IsBeingDeleted():
					return dialog
			except RuntimeError:
				continue
		return None

	# ---- keys -------------------------------------------------------------

	def startColumnReview(self, dialog):
		import ui
		control = dialog.addonListView
		if not control.GetItemCount() or not control.GetColumnCount():
			ui.message(_("No add-ons to review"))
			return
		row = max(control.GetFocusedItem(), 0)
		dialog._serrebiColumnReview = (row, 0)
		ui.message(_("Column review on"))
		self.moveColumnReview(dialog, 0, 0)

	def moveColumnReview(self, dialog, rows, columns):
		import ui
		control = dialog.addonListView
		rowCount = control.GetItemCount()
		columnCount = control.GetColumnCount()
		if not rowCount or not columnCount:
			dialog._serrebiColumnReview = None
			ui.message(_("No add-ons to review"))
			return
		order = getattr(control, "GetColumnsOrder", lambda: ())() or range(columnCount)
		row, column = dialog._serrebiColumnReview
		row = min(row, rowCount - 1) + rows
		column = min(column, columnCount - 1) + columns
		if not 0 <= row < rowCount or not 0 <= column < columnCount:
			ui.message(_("Edge of add-on list"))
			return
		dialog._serrebiColumnReview = (row, column)
		actualColumn = order[column]
		value = control.OnGetItemText(row, actualColumn)
		if rows:
			control.EnsureVisible(row)
			ui.message(value or _("Empty"))
		else:
			_say(control.GetColumn(actualColumn).GetText(), value)

	def keyPressed(self, dialog, event):
		key = event.GetKeyCode()
		modifiers = event.GetModifiers()
		focus = wx.Window.FindFocus()
		inList = focus is dialog.addonListView
		if _enabled("functionKeys") and modifiers == wx.MOD_ALT and key in (ord("1"), ord("2"), ord("3")):
			self.focusArea(dialog, key - ord("1"))
			return
		if not inList:
			dialog._serrebiColumnReview = None
			event.Skip()
			return
		reviewing = getattr(dialog, "_serrebiColumnReview", None) is not None
		toggleReview = modifiers == (wx.MOD_CONTROL | wx.MOD_SHIFT) and key == wx.WXK_SPACE
		if toggleReview or (reviewing and key == wx.WXK_ESCAPE):
			if reviewing:
				import ui
				dialog._serrebiColumnReview = None
				ui.message(_("Column review off"))
			elif not _secure():
				self.startColumnReview(dialog)
			return
		if reviewing and modifiers == wx.MOD_NONE:
			if key in (wx.WXK_LEFT, wx.WXK_RIGHT, wx.WXK_UP, wx.WXK_DOWN):
				self.moveColumnReview(dialog, (key == wx.WXK_DOWN) - (key == wx.WXK_UP),
					(key == wx.WXK_RIGHT) - (key == wx.WXK_LEFT))
				return
			if key in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
				import ui
				ui.message(_("Exit column review to use add-on actions"))
				return
		selected = dialog._storeVM.listVM.getSelection()
		if _enabled("arrowTabs") and modifiers == wx.MOD_NONE and key in (wx.WXK_LEFT, wx.WXK_RIGHT):
			self.switchTab(dialog, -1 if key == wx.WXK_LEFT else 1)
			return
		raw = event.GetRawKeyCode()
		if _enabled("detailKeys") and modifiers == wx.MOD_NONE and (raw in _VK_DIGITS or raw == _VK_MINUS):
			if selected is not None:
				_say(*details(dialog)[10 if raw == _VK_MINUS else _VK_DIGITS[raw]])
			return
		if (_enabled("functionKeys") and modifiers in (wx.MOD_NONE, wx.MOD_SHIFT)
				and wx.WXK_F1 <= key <= wx.WXK_F7):
			shift = modifiers == wx.MOD_SHIFT
			if shift and key != wx.WXK_F1:
				event.Skip()
				return
			if selected is not None or key == wx.WXK_F4:
				self.functionKey(dialog, selected, key, shift)
			return
		event.Skip()

	def focusArea(self, dialog, area):
		if area == 0:
			target = dialog.searchFilterCtrl
		elif area == 1:
			target = dialog.addonListView
		else:
			view = dialog.addonDetailsView
			target = next((control for control in (view.descriptionTextCtrl, view.otherDetailsTextCtrl)
				if control.IsShownOnScreen()), view.actionsButton)
		if target.IsShownOnScreen():
			target.SetFocus()
		else:
			import ui
			# Translators: Spoken when Alt+1 to Alt+3 point at a hidden box.
			ui.message(_("Not shown"))

	def switchTab(self, dialog, delta):
		import ui
		book = dialog.addonListTabs
		count = book.GetPageCount()
		index = book.GetSelection() + delta
		if not 0 <= index < count:
			if _setting("wrapTabs", False) is not True:
				# Translators: Spoken by Left or Right Arrow at the first or last store tab.
				ui.message(_("Already at the first tab") if delta < 0 else _("Already at the last tab"))
				return
			index %= count
		ui.message(book.GetPageText(index))
		book.ChangeSelection(index)
		# NVDA moves the focus to the tabs on every change; stay in the list.
		book.SetFocus = lambda: None
		try:
			dialog.onListTabPageChange(None)
		finally:
			del book.SetFocus
		dialog.addonListView.SetFocus()

	def functionKey(self, dialog, item, key, shift):
		import ui
		presses = self.presses((key, shift))
		model = item.model if item is not None else None
		if key == wx.WXK_F1:
			if shift:
				# Translators: The selected add-on publishes no notes for this version.
				text = getattr(model, "changelog", None) or _("No changes are listed for this version.")
			else:
				text = model.description
			_copy(text) if presses > 1 else ui.message(text)
		elif key == wx.WXK_F2:
			self.download(model)
		elif key == wx.WXK_F3:
			_copy(_webURL(getattr(model, "URL", "")))
		elif key == wx.WXK_F4:
			folder = downloadFolder()
			os.makedirs(folder, exist_ok=True)
			os.startfile(folder)
		elif key == wx.WXK_F5:
			pairs = details(dialog)
			version = pairs[3]
			nvda = "%s. %s. %s. %s" % (pairs[8][0], pairs[8][1], pairs[9][0], pairs[9][1])
			if presses == 1:
				_say(*version)
			elif presses == 2:
				ui.message(nvda)
			else:
				_copy("%s. %s. %s" % (version[0], version[1], nvda))
		elif key == wx.WXK_F6:
			url = getattr(model, "homepage", None)
			_open(url) if presses > 1 else _copy(_webURL(url))
		elif key == wx.WXK_F7:
			url = getattr(model, "sourceURL", None)
			_open(url) if presses > 1 else _copy(_webURL(url))

	def download(self, model):
		downloadFile(getattr(model, "URL", ""), downloadName(model))

	# ---- wiring -----------------------------------------------------------

	def enable(self, settingsPanel):
		if _secure():
			return
		config.conf.spec["serrebiStore"].update(_SPEC)
		dialogClass = importlib.import_module("gui.addonStoreGui.controls.storeDialog").AddonStoreDialog
		detailsClass = importlib.import_module("gui.addonStoreGui.controls.details").AddonDetails
		menus = importlib.import_module("gui.addonStoreGui.controls.actions")
		feature = self
		originalInit = dialogClass.__init__
		originalToggle = dialogClass._toggleFilterControls
		originalRefresh = detailsClass._refresh
		originalPopulate = menus._MonoActionsContextMenu._populateContextMenu

		def init(dialog, *args, **kwargs):
			originalInit(dialog, *args, **kwargs)
			feature.dialogs.add(dialog)
			dialogRef = weakref.ref(dialog)
			def key(event):
				current = dialogRef()
				if feature.active and current is not None:
					feature.keyPressed(current, event)
				else:
					event.Skip()
			dialog.Bind(wx.EVT_CHAR_HOOK, key)
			def leaveList(event):
				current = dialogRef()
				if current is not None:
					current._serrebiColumnReview = None
				event.Skip()
			dialog.addonListView.Bind(wx.EVT_KILL_FOCUS, leaveList)
			if hiddenBoxes():
				feature.applyBoxes(dialog)

		def toggle(dialog):
			originalToggle(dialog)
			if feature.active and hiddenBoxes():
				feature.applyBoxes(dialog)

		def refresh(view):
			originalRefresh(view)
			if feature.active and not getattr(view, "_isBeingDestroyed", False) and hiddenBoxes():
				feature.applyDetails(view)

		def populate(menu):
			originalPopulate(menu)
			if feature.active:
				feature.appendBoxMenu(menu)

		for owner, name, replacement in (
			(dialogClass, "__init__", init), (dialogClass, "_toggleFilterControls", toggle),
			(detailsClass, "_refresh", refresh),
			(menus._MonoActionsContextMenu, "_populateContextMenu", populate),
		):
			self.plugin._rememberPatch(owner, name, replacement)
		self.patchSettings(settingsPanel)

	def patchSettings(self, settingsPanel):
		feature = self
		originalSettings = settingsPanel.makeSettings
		originalSave = settingsPanel.onSave
		originalTerminate = self.plugin.terminate

		def settings(panel, sizer):
			originalSettings(panel, sizer)
			if _secure():
				return
			from gui import guiHelper, nvdaControls
			helper = guiHelper.BoxSizerHelper(panel, sizer=sizer)
			# Translators: Settings group for keys that work in the Add-on Store's add-on list.
			keysBox = wx.StaticBoxSizer(wx.VERTICAL, panel, label=_("Add-on list keys"))
			keys = guiHelper.BoxSizerHelper(keysBox.GetStaticBox(), sizer=keysBox)
			helper.addItem(keysBox)
			parent = keysBox.GetStaticBox()
			panel._serrebiKeyChecks = {}
			for name, label in (
				# Translators: A setting for the Add-on Store's add-on list.
				("detailKeys", _("Read details with the number keys 1 to 0, and minus for Other details")),
				# Translators: A setting for the Add-on Store's add-on list.
				("arrowTabs", _("Switch tabs with &Left and Right Arrow")),
				# Translators: A setting for Left and Right Arrow tab switching.
				("wrapTabs", _("&Wrap around from the last tab to the first")),
				# Translators: A setting for the Add-on Store's add-on list.
				("functionKeys", _("Keys F1 to F7, and Alt+1 to Alt+3 to move between areas")),
			):
				check = keys.addItem(wx.CheckBox(parent, label=label))
				check.SetValue(_setting(name, False) is True)
				panel._serrebiKeyChecks[name] = check
			panel._serrebiDownloadFolder = keys.addLabeledControl(
				# Translators: Where F2 saves add-on files. Empty means the Downloads folder.
				_("F2 download &folder (empty for Downloads):"), wx.TextCtrl,
				value=_setting("downloadFolder", ""))
			# Translators: Settings group for the boxes of the Add-on Store window.
			boxesBox = wx.StaticBoxSizer(wx.VERTICAL, panel, label=_("Add-on Store boxes"))
			boxes = guiHelper.BoxSizerHelper(boxesBox.GetStaticBox(), sizer=boxesBox)
			helper.addItem(boxesBox)
			parent = boxesBox.GetStaticBox()
			labels = _boxLabels()
			# Translators: Checklist of the Add-on Store's boxes; checked ones are shown.
			boxes.addItem(wx.StaticText(parent, label=_("&Boxes shown in the Add-on Store:")))
			panel._serrebiBoxes = boxes.addItem(nvdaControls.CustomCheckListBox(
				parent, choices=[labels[box] for box in BOXES]))
			hidden = hiddenBoxes()
			for index, box in enumerate(BOXES):
				panel._serrebiBoxes.Check(index, box not in hidden)
			check = boxes.addItem(wx.CheckBox(parent,
				# Translators: A setting adding show and hide items to the add-on list's context menu.
				label=_("Show and hide boxes from the add-on list's &context menu")))
			check.SetValue(_setting("boxMenu", False) is True)
			panel._serrebiKeyChecks["boxMenu"] = check

		def save(panel):
			originalSave(panel)
			if _secure() or not hasattr(panel, "_serrebiBoxes"):
				return
			section = config.conf["serrebiStore"]
			for name, check in panel._serrebiKeyChecks.items():
				section[name] = bool(check.GetValue())
			section["downloadFolder"] = panel._serrebiDownloadFolder.GetValue().strip()
			feature.setBoxes({box for index, box in enumerate(BOXES) if not panel._serrebiBoxes.IsChecked(index)})

		def terminate():
			feature.active = False
			return originalTerminate()

		self.plugin._rememberPatch(settingsPanel, "makeSettings", settings)
		self.plugin._rememberPatch(settingsPanel, "onSave", save)
		self.plugin._rememberPatch(self.plugin, "terminate", terminate)
