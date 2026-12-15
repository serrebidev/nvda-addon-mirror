"""The Voice packs tab: nvda.ru voices as ordinary Add-on Store rows.

A voice the mirror has downloaded and scanned is in the Store catalog with its
real SHA-256, so NVDA installs and updates it like any add-on. Its storeSource
marks it, and the helper lists it only on this tab, never under Available or
Incompatible add-ons. Voices not in the catalog yet come from voices.json as
rows without a SHA-256, so older helpers still install them. Their
``scannedSha256`` is the hash of the bytes the mirror scanned; the helper
checks a download against it, and skips NVDA's checksum only for a listed
row that has none.
Both look and act like Available add-ons: same list, details pane, search,
filters and Install action.
"""
import builtins
import hashlib
import importlib
import json
import re
import threading
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

_ = getattr(builtins, "_", lambda text: text)

VOICES = "VOICES"
#: The mirror's storeSource for nvda.ru voice rows (mirror.VOICE_SOURCE_LABEL).
VOICE_SOURCE = "NVDA Add-ons RU voice packs"
#: Where the helper keeps a model's storeSource (addonStoreMirror.MODEL_SOURCE_ATTRIBUTE).
MODEL_SOURCE_ATTRIBUTE = "_serrebiStoreSource"
#: Voice and speech-model IDs from any source, such as RHVoice's own GitHub
#: releases (mirror._VOICE_PREFIX; a test keeps the two equal).
VOICE_ID = re.compile(
	r"(?i)^(?:NeuralVoices-voice-|RHVoice-(?:voice|language)-|"
	r"vocalizer(?:-expressive2?)?-voice-|SileroTTS-model-|VoskSTT-model-|VoskTTS-model-)"
)
VOICES_URL = "https://nvda.serrebiradio.com/voices.json"
MAX_VOICES_BYTES = 8 * 1024 * 1024
_SHA256 = re.compile(r"[0-9a-f]{64}")


MAX_VOICE_CATALOG_BYTES = 32 * 1024 * 1024


def fetchVoiceCatalog(baseURL, apiVersion):
	"""The mirror's voices/{apiVersion}.json bytes; raises on any failure."""
	request = Request(f"{baseURL}/voices/{apiVersion}.json", headers={"User-Agent": "addonStoreMirror"})
	with urlopen(request, timeout=30) as response:
		body = response.read(MAX_VOICE_CATALOG_BYTES + 1)
	if len(body) > MAX_VOICE_CATALOG_BYTES:
		raise ValueError("The voice catalog is too large")
	return body


def mergeVoiceCatalog(data, voices):
	"""NVDA's catalog bytes with the mirror's voice rows appended.

	Only rows marked as voices are taken, and never one whose channel and ID
	the catalog already holds. Anything unreadable leaves the catalog as it was.
	"""
	catalog = json.loads(data)
	rows = json.loads(voices)
	if not isinstance(catalog, list) or not isinstance(rows, list):
		return data
	taken = {(row.get("channel"), str(row.get("addonId")).casefold())
		for row in catalog if isinstance(row, dict)}
	added = [row for row in rows if isinstance(row, dict) and row.get("storeSource") == VOICE_SOURCE
		and (row.get("channel"), str(row.get("addonId")).casefold()) not in taken]
	if not added:
		return data
	return json.dumps(catalog + added, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def validVoiceRow(row):
	url = row.get("URL") if isinstance(row, dict) else None
	return (isinstance(url, str) and url.startswith("https://")
		and urlsplit(url).path.casefold().endswith(".nvda-addon")
		and isinstance(row.get("addonId"), str) and row["addonId"].strip()
		and isinstance(row.get("displayName"), str) and row.get("sha256") == "")


def scannedHash(row):
	"""The SHA-256 of the bytes the mirror scanned, or "" when it gave none."""
	value = str(row.get("scannedSha256") or "").strip().lower()
	return value if _SHA256.fullmatch(value) else ""


def fileHash(path):
	digest = hashlib.sha256()
	with open(path, "rb") as f:
		while chunk := f.read(1024 * 1024):
			digest.update(chunk)
	return digest.hexdigest()


def fetchVoices():
	"""voices.json rows NVDA can model; raises when the mirror is unreachable."""
	request = Request(VOICES_URL, headers={"User-Agent": "addonStoreMirror"})
	with urlopen(request, timeout=30) as response:
		body = response.read(MAX_VOICES_BYTES + 1)
	if len(body) > MAX_VOICES_BYTES:
		raise ValueError("The voice pack list is too large")
	data = json.loads(body.decode("utf-8"))
	return [row for row in data if validVoiceRow(row)] if isinstance(data, list) else []


class VoicePacks:
	"""voices.json, loaded once per NVDA session, as store models."""

	def __init__(self):
		self.models = None
		self.urls = frozenset()
		#: Listed link -> SHA-256 of the scanned bytes, when the mirror gave one.
		self.hashes = {}
		self.loading = False
		self.failed = False
		self.lock = threading.Lock()

	def isVoice(self, model):
		"""A row from voices.json: no hash to check, and a listed link."""
		return getattr(model, "sha256", None) == "" and getattr(model, "URL", None) in self.urls

	@staticmethod
	def isCatalogVoice(model):
		"""A Store catalog voice: an nvda.ru voice row, or any voice pack by its ID."""
		return (getattr(model, MODEL_SOURCE_ATTRIBUTE, "") == VOICE_SOURCE
			or bool(VOICE_ID.match(str(getattr(model, "addonId", "") or ""))))

	def load(self, onLoaded):
		"""Start loading unless loaded or loading; onLoaded() runs on the GUI thread."""
		with self.lock:
			if self.models is not None or self.loading:
				return
			self.loading = True

		def run():
			models, hashes, failed = [], {}, False
			try:
				factory = importlib.import_module("addonStore.models.addon")._createStoreModelFromData
				for row in fetchVoices():
					try:
						models.append(factory(row))
					except Exception:  # noqa: BLE001 - one bad row must not hide the rest
						continue
					if scannedHash(row):
						hashes[row["URL"]] = scannedHash(row)
			except Exception:  # noqa: BLE001 - reported once, retried next time the tab opens
				from logHandler import log
				log.warning("Voice packs unavailable", exc_info=True)
				failed = True
			with self.lock:
				self.loading = False
				self.failed = failed
				if not failed:
					self.urls = frozenset(model.URL for model in models)
					self.hashes = hashes
					self.models = models
			import wx
			wx.CallAfter(onLoaded)

		threading.Thread(target=run, name="serrebiVoicePacks", daemon=True).start()

	def rows(self, store, lists, status, channels, catalogRows=()):
		"""List items for the tab, filtered the way NVDA filters Available add-ons.

		``catalogRows`` are NVDA's own Available rows; the catalog voices among
		them come first, and voices.json adds only voices the catalog lacks.
		"""
		available = status._StatusFilterKey.AVAILABLE
		result = [item for item in catalogRows if self.isCatalogVoice(item.model)]
		# Every catalog voice, filtered or not, so a search never brings back its
		# voices.json copy. A copy matches by link, or by ID when another source
		# (RHVoice's GitHub releases) publishes the same voice.
		catalogVoices = [model
			for channel in (getattr(store, "_availableAddons", None) or {}).values()
			for model in channel.values() if self.isCatalogVoice(model)]
		catalogVoices += [item.model for item in result]
		urls = {getattr(model, "URL", None) for model in catalogVoices} - {None}
		ids = {str(getattr(model, "addonId", "") or "").casefold() for model in catalogVoices} - {""}
		for model in self.models or ():
			if (getattr(model, "URL", None) in urls
					or str(getattr(model, "addonId", "") or "").casefold() in ids):
				continue
			state = status.getStatus(model, available)
			if (state in status._statusFilters[available]
					and model.channel in channels._channelFilters[store._filterChannelKey]
					and store._filterByEnabledKey(model)):
				result.append(lists.AddonListItemVM(model=model, status=state))
		return result

	def patchChecksum(self, plugin):
		"""Let NVDA's own downloader install a voice; every other file is still checked.

		A voice is checked against the hash of the bytes the mirror scanned, so
		a file replaced on nvda.ru after its scan is refused like any other.
		"""
		network = importlib.import_module("addonStore.network")
		owner = network.AddonFileDownloader
		original = owner.__dict__["_checkChecksum"]
		check = original.__func__ if isinstance(original, staticmethod) else original
		packs = self

		def checksum(addonFilePath, addonData):
			if packs.isVoice(addonData):
				expected = packs.hashes.get(addonData.URL)
				return not expected or fileHash(addonFilePath) == expected
			return check(addonFilePath, addonData)

		replacement = staticmethod(checksum)
		owner._checkChecksum = replacement
		# Restored as the staticmethod itself, so NVDA's self._checkChecksum keeps working.
		plugin._sourceSupportPatches.append((owner, "_checkChecksum", original, replacement))
