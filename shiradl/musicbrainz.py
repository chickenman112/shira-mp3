"""Match a recording and release together before exposing MusicBrainz fields."""

import datetime
import logging
import re
import sys
import time
from importlib.metadata import version as _pkg_version

from requests.exceptions import ConnectionError, Timeout
from requests_cache import CachedSession

from .metadata import clean_title
from .tagging import Tags

logger = logging.getLogger(__name__)
REQUEST_TIMEOUT = (3.05, 8)
RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


def _normalize(value: str) -> str:
	value = value.strip().casefold().replace("／", "/")
	value = re.sub(r"(?<=\b)0+(?=[1-9])", "", value)
	value = re.sub(r"\s?(?:ft\. \b.+\b|\(feat\.?.+\))", "", value)
	return re.sub(r"[‐‑‒–—―⁃－]", "-", value.replace(",", "")).strip()


def normalized_compare_regex(in1: str, in2: str, strict=True, debug=False):
	left, right = _normalize(in1), _normalize(in2)
	return bool(left) and (left == right if strict else left in right)


def check_bareartist_match(artist, artist_data):
	return bool(artist) and artist.strip().casefold() in {
		(artist_data.get(key) or "").strip().casefold() for key in ("name", "sort-name")
	}


def _credit_names(credits):
	return [c.get("name") or c["artist"]["name"] for c in credits]


def check_artist_match(artist, acred_list):
	"""Require the entire credit, including collaborators, in credited order."""
	if not artist or not acred_list:
		return False
	if len(acred_list) == 1:
		return (
			check_bareartist_match(artist, acred_list[0]["artist"])
			or artist.strip().casefold() == (acred_list[0].get("name") or "").strip().casefold()
		)

	for names in (_credit_names(acred_list), [c["artist"]["name"] for c in acred_list]):
		joined = "".join(
			name + ((acred_list[i].get("joinphrase") or " & ") if i < len(names) - 1 else "")
			for i, name in enumerate(names)
		)
		formats = [joined, " & ".join(names), ", ".join(names[:-1]) + " & " + names[-1]]
		if any(artist.strip().casefold() == value.strip().casefold() for value in formats):
			return True
	return False


def _album_rank(album, release):
	title = release.get("title") or ""
	if not title or not album.strip():
		return 0
	if album.strip().casefold() == title.strip().casefold():
		return 3
	base = re.sub(r"\s*\(single\)$", "", album, flags=re.I).strip()
	if normalized_compare_regex(base, title):
		return 2
	return int(normalized_compare_regex(base, title, strict=False))


def check_barealbum_match(album, r_dict):
	return _album_rank(album, r_dict) >= 2


def check_barealbum_match2(album, r_dict):
	return _album_rank(album, r_dict) > 0


def check_album_match(album, r_dict, title_match, artist_match):
	return _album_rank(album, r_dict) >= (1 if title_match and artist_match else 2)


def check_title_match(title, r_dict, debug=False):
	return normalized_compare_regex(title, r_dict.get("title") or "")


def get_mb_artistids(a_list, return_single=False):
	ids = [credit["artist"].get("id") for credit in a_list]
	if not ids or not all(ids):
		return None
	return ids[0] if len(ids) == 1 or return_single else ids


def _release_track(recording, release, track_number, disc_number):
	"""Find a specific track only within the matched release's media."""
	matches = []
	for medium in release.get("media") or ():
		# Recording search uses 'track'. Release lookups use 'tracks'.
		for track in medium.get("track") or medium.get("tracks") or ():
			if not track.get("id"):
				continue
			link = (track.get("recording") or {}).get("id")
			if link and link != recording["id"]:
				continue
			if not link and not check_title_match(recording["title"], track):
				continue
			score = 0
			for expected, actual in (
				(disc_number, medium.get("position")),
				(track_number, track.get("position") or track.get("number")),
			):
				if expected and actual and str(actual).isdigit():
					if int(expected) != int(actual):
						break
					score += 1
			else:
				matches.append((score, track["id"]))
	if not matches:
		return 0, None
	best = max(score for score, _ in matches)
	ids = {track_id for score, track_id in matches if score == best}
	return best, next(iter(ids)) if len(ids) == 1 else None


def _quoted(value):
	return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


class MBSong:
	def __init__(
		self, title="", artist="", album="", debug=False, skip_clean_title=False,
		cache_lifetime_seconds=3600, *, track_number=None, disc_number=None,
	):
		if not title:
			raise ValueError("title is required")
		self.title = title if skip_clean_title else (clean_title(title) or title)
		self.artist = artist
		self.album = album
		self.track_number = track_number
		self.disc_number = disc_number
		self.base = "https://musicbrainz.org/ws/2"
		self.req = CachedSession("shira_requests_cache", expire_after=cache_lifetime_seconds, use_cache_dir=True)
		self.head = {"User-Agent": f"shiradl/{_pkg_version('shiradl')} ( https://github.com/chickenman112/shira-mp3 )"}
		self.debug = debug
		self._clear_match()

	def _clear_match(self):
		self.song_dict = None
		self.artist_dict = None
		self.album_dict = None
		self.mb_trackid = None
		self.mb_releasetrackid = None
		self.mb_releasegroupid = None
		self.mb_artistid = None
		self.mb_albumartistid = None

	def _search(self, entity, query):
		for attempt in range(2):
			try:
				res = self.req.get(
					f"{self.base}/{entity}", params={"query": query, "fmt": "json"},
					headers=self.head, timeout=REQUEST_TIMEOUT, allow_redirects=False,
				)
			except (ConnectionError, Timeout):
				if attempt:
					raise
			else:
				if self.debug:
					print(f"MusicBrainz {entity} HTTP {res.status_code}", file=sys.stderr)
				if 200 <= res.status_code < 300:
					results = res.json().get(entity + "s")
					if not isinstance(results, list):
						raise ValueError(f"Invalid MusicBrainz {entity} response")
					return results
				if attempt or res.status_code not in RETRYABLE_STATUS:
					raise RuntimeError(f"MusicBrainz {entity} HTTP {res.status_code}")
			time.sleep(1)

	def fetch_song(self):
		self._clear_match()
		query = f"recording:{_quoted(self.title)} AND artist:{_quoted(self.artist)}"
		if self.album:
			query += f" AND release:{_quoted(self.album)}"
		self.save_song_dict(self._search("recording", query))
		if self.song_dict is None and self.artist:
			self.fetch_artist()

	def fetch_artist(self):
		self.save_artist_dict(self._search("artist", _quoted(self.artist)))

	def save_song_dict(self, tracks):
		"""Rank complete pairs across every result. Never combine rejected candidates."""
		self._clear_match()
		candidates = []
		for recording in tracks:
			if not recording.get("id") or not check_title_match(self.title, recording):
				continue
			if not check_artist_match(self.artist, recording.get("artist-credit")):
				continue
			exact_title = self.title.casefold() == recording["title"].casefold()
			if not self.album:
				candidates.append(((0, exact_title, 0), recording, None, None))
				continue
			for release in recording.get("releases") or ():
				rank = _album_rank(self.album, release)
				if not rank:
					continue
				score, track_id = _release_track(recording, release, self.track_number, self.disc_number)
				candidates.append(((rank, exact_title, score), recording, release, track_id))

		if self.debug:
			print(f"MusicBrainz found {len(candidates)} matching candidates", file=sys.stderr)
		if not candidates:
			return
		best = max(candidate[0] for candidate in candidates)
		finalists = [candidate for candidate in candidates if candidate[0] == best]
		if len({candidate[1]["id"] for candidate in finalists}) != 1:
			return

		# Multiple editions may share a recording. Keep only what they agree on.
		_, recording, release, track_id = finalists[0]
		self.song_dict = recording
		self.mb_trackid = recording["id"]
		self.artist_dict = recording["artist-credit"]
		self.mb_artistid = get_mb_artistids(self.artist_dict)
		if not release or any(item[2] != release for item in finalists[1:]):
			return
		self.album_dict = release
		self.mb_releasegroupid = (release.get("release-group") or {}).get("id")
		self.mb_albumartistid = get_mb_artistids(release.get("artist-credit") or [])
		self.mb_releasetrackid = track_id

	def save_artist_dict(self, artists):
		self._clear_match()
		matches = {a["id"]: a for a in artists if a.get("id") and check_bareartist_match(self.artist, a)}
		if len(matches) == 1:
			self.mb_artistid, self.artist_dict = next(iter(matches.items()))

	def get_date_str(self):
		"""Do not invent January 1 for records whose only known date is a year."""
		value = (self.album_dict or {}).get("date") or (self.song_dict or {}).get("first-release-date")
		if not value:
			return None
		value = str(value)
		if re.fullmatch(r"[1-9]\d{3}", value):
			return value
		if re.fullmatch(r"\d{4}-?(?:0[1-9]|1[0-2])", value):
			return value[:4]
		try:
			return datetime.date.fromisoformat(value).isoformat()
		except ValueError:
			return None

	def get_mbid_tags(self):
		return {
			"mb_trackid": self.mb_trackid,
			"mb_releasetrackid": self.mb_releasetrackid,
			"mb_releasegroupid": self.mb_releasegroupid,
			"mb_artistid": self.mb_artistid,
			"mb_albumartistid": self.mb_albumartistid,
		}

	def get_mb_tags(self):
		artist = self.artist_dict
		if isinstance(artist, list):
			artist = " & ".join(_credit_names(artist))
		elif artist:
			artist = artist["name"]
		return {
			"title": (self.song_dict or {}).get("title"),
			"artist": artist,
			"album": (self.album_dict or {}).get("title"),
		}


def musicbrainz_enrich_tags(
	tags: Tags, skip_encode=False, exclude_tags=None, use_mbid_data=True, *, preserve_title=False,
):
	"""Add only confirmed fields. MediaFile serializes textual IDs for both MP3 and M4A."""
	excluded = exclude_tags or ()
	if "mb*" in excluded or not tags.get("title") or not tags.get("artist"):
		return tags
	artist = tags["artist"]
	if isinstance(artist, list):
		artist = " & ".join(artist)
	try:
		mb = MBSong(
			title=tags["title"], artist=artist, album=tags.get("album") or "",
			track_number=tags.get("track"), disc_number=tags.get("disc"),
		)
		mb.fetch_song()
		updates = {}
		if use_mbid_data:
			if isinstance(mb.artist_dict, list):
				updates["artist"] = _credit_names(mb.artist_dict)
			elif mb.artist_dict:
				updates["artist"] = mb.artist_dict["name"]
			if mb.album_dict:
				updates["album"] = mb.album_dict["title"]
				if credits := mb.album_dict.get("artist-credit"):
					names = _credit_names(credits)
					updates["albumartist"] = names[0] if len(names) == 1 else names
			if mb.song_dict and not preserve_title:
				updates["title"] = mb.song_dict["title"]
			if date := mb.get_date_str():
				if len(date) > 4:
					updates["date"] = date
				if len(date) > 4 or not tags.get("date"):
					updates["year"] = date[:4]

		for key, value in mb.get_mbid_tags().items():
			if value and key not in excluded:
				updates[key] = value
	except Exception as error:
		# Optional metadata must not prevent a download or leave half-applied fields.
		logger.warning("Skipping MusicBrainz after %s", type(error).__name__)
		return tags

	tags.update(updates)
	return tags
