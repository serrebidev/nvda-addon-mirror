"""Release ordering for the mirror catalog and NVDA's store update checks."""
import builtins
import re

_ = getattr(builtins, "_", lambda text: text)
_STAGES = {
	"dev": 0, "nightly": 0, "snapshot": 0, "a": 1, "alpha": 1,
	"b": 2, "beta": 2, "pre": 2, "preview": 2, "rc": 3,
}
_STABLE = 4
_VERSION = re.compile(
	r"v?(?P<core>[0-9]+(?:[._][0-9]+)*)"
	r"(?:[-._]?(?P<stage>" + "|".join(_STAGES) + r")[-._]?(?P<build>[0-9]+)?)?"
	r"(?:\+[0-9a-z.-]+)?", re.IGNORECASE,
)


def versionKey(version):
	"""Comparable numeric release, prerelease stage and build, or None."""
	match = _VERSION.fullmatch((version or "").strip())
	if not match:
		return None
	parts = [int(part) for part in re.split(r"[._]", match["core"])]
	while len(parts) > 3 and not parts[-1]:
		parts.pop()
	parts.extend([0] * (3 - len(parts)))
	return tuple(parts), _STAGES.get((match["stage"] or "").lower(), _STABLE), int(match["build"] or 0)


def prereleaseChannel(version):
	match = _VERSION.fullmatch((version or "").strip())
	if match and match["stage"]:
		return "dev" if _STAGES[match["stage"].lower()] <= 1 else "beta"
	return None


def patchVersionComparison(status, dataManager, patch, installedStoreType):
	original = status._canUpdateAddon

	def canUpdate(available, installed):
		candidate = versionKey(available.addonVersionName)
		current = versionKey(getattr(installed, "addonVersionName", None) or getattr(installed, "version", None))
		if isinstance(installed, installedStoreType) and installed._addonHandlerModel is not None:
			manifest = versionKey(installed._addonHandlerModel.version)
			# An unmarked manifest can belong to a prerelease with the same base.
			if manifest is not None and (current is None or manifest[0] != current[0] or manifest[1] < _STABLE):
				current = manifest
		if candidate is not None and current is not None:
			return candidate > current
		return original(available, installed)

	patch(status, "_canUpdateAddon", canUpdate)
	patch(dataManager, "_canUpdateAddon", canUpdate)


def isOlderStable(model):
	installed = model._addonHandlerModel
	if (model.channel.value != "stable" or installed is None or not model.isCompatible
			or model.isPendingRemove or model._anyPendingInstallForId):
		return False
	candidate, current = versionKey(model.addonVersionName), versionKey(installed.version)
	return candidate is not None and current is not None and candidate < current


def install(status, dataManager, store, patch):
	from addonStore.models.addon import InstalledAddonStoreModel

	patchVersionComparison(status, dataManager, patch, InstalledAddonStoreModel)
	vmClass = store.AddonStoreVM
	originalRows = vmClass._createListItemVMs
	originalActions = vmClass._makeActionsList

	def rows(vm):
		result = originalRows(vm)
		if vm._filteredStatusKey == status._StatusFilterKey.UPDATE:
			return [row for row in result if row.status != status.AvailableAddonStatus.REPLACE_SIDE_LOAD]
		return result

	def actions(vm):
		from gui.addonStoreGui.viewModels.action import AddonActionVM

		def canInstallOlder(item):
			return (item is not None and vm._filteredStatusKey == status._StatusFilterKey.AVAILABLE
				and item.status not in status._installingStatuses and isOlderStable(item.model))

		def installOlder(item):
			import gui
			import wx

			if not canInstallOlder(item):
				return
			model = item.model
			# Translators: Confirmation for deliberately replacing an installed add-on with an older version.
			answer = gui.messageBox(
				_("Replace {name} {installed} with the older stable version {available}?").format(
					name=model.displayName, installed=model._addonHandlerModel.version,
					available=model.addonVersionName,
				),
				_("Install older version"), wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
			)
			if answer == wx.YES and canInstallOlder(item):
				vm.getAddon(item)

		return originalActions(vm) + [AddonActionVM(
			# Translators: Action on an older stable release in the Available add-ons tab.
			displayName=_("Install &older version..."),
			actionHandler=installOlder, validCheck=canInstallOlder,
			actionTarget=vm.listVM.getSelection(),
		)]

	patch(vmClass, "_createListItemVMs", rows)
	patch(vmClass, "_makeActionsList", actions)
