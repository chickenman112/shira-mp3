import datetime
import re
from pathlib import Path

from .tagging import Tags, cover_urls, prepare_cover
from .tagging import get_1x1_cover as get_1x1_cover  # Public alias retained for existing callers.

TIGER_SINGLE = "tiger:is_single:true"


def parse_datestring(datestr: str):
	"""Parse YYYYMMDD or YYYY-MM-DD, rejecting impossible calendar dates."""
	if not re.fullmatch(r"\d{8}|\d{4}-\d{2}-\d{2}", datestr):
		raise ValueError(f"Expected YYYYMMDD or YYYY-MM-DD, got {datestr!r}")
	year, month, day = datetime.date.fromisoformat(datestr).isoformat().split("-")
	return {"year": year, "month": month, "day": day}


def get_year(track: dict, ytmusic_album: dict | None = None) -> tuple[str | None, str | None]:
	"""Keep year-only dates at their original precision and omit unknown values."""
	for value in (track.get("release_date"), track.get("upload_date")):
		text = str(value or "").strip()
		if re.fullmatch(r"\d{4}(?:-?(?:0[1-9]|1[0-2]))?", text) and int(text[:4]):
			return text[:4], None
		try:
			parts = parse_datestring(text)
		except ValueError:
			continue
		return parts["year"], "{year}-{month}-{day}T00:00:00Z".format(**parts)
	for value in ((ytmusic_album or {}).get("year"), track.get("release_year")):
		year = str(value or "").strip()
		if re.fullmatch(r"\d{4}", year) and int(year):
			return year, None
	return None, None


def _first_text(info: dict, *keys: str) -> str:
	for key in keys:
		value = info.get(key)
		if isinstance(value, str) and value.strip() and value.strip().lower() != "null":
			return value.strip()
	return ""


def _youtube_title_artist(info: dict) -> tuple[str, str]:
	title = _first_text(info, "title", "fulltitle", "track", "alt_title")
	artist = _first_text(info, "artist")
	channel = _first_text(info, "channel", "creator", "uploader")
	if title.count(" - ") == 1:
		left, right = (s.strip() for s in title.split(" - ", 1))
		credit = (artist or channel).casefold()
		if left and right:
			if right.casefold() == credit:
				# A song-first title with a known artist after the dash.
				return left, artist or right
			if re.search(r"\b(remix|animatic)\b", left, re.I):
				# Without a reliable artist match, keep the whole title.
				return title, artist or channel
			if re.fullmatch(r"(?:\S+ )?(?:remix|animatic)", right, re.I):
				return title, artist or channel
			return right, artist or left
	return title, artist or channel


def get_youtube_maxres_thumbnail(info: dict) -> str:
	"""Select a candidate without doing I/O. prepare_cover validates the image."""
	return next(cover_urls(info), "")


def _positive_int(value: object, fallback: int = 1) -> int:
	try:
		number = int(value)
	except (ValueError, TypeError, OverflowError):
		return fallback
	return number if number > 0 else fallback


def smart_metadata(
	info: dict, temp_location: Path, cover_format="JPEG", cover_crop_method="auto",
	*, fetch_cover=False, preserve_title=False,
) -> Tags:
	"""Build fallback tags without relying on optional metadata or artwork."""
	domain = str(info.get("webpage_url_domain") or "").lower().rstrip(".")
	soundcloud = (
		info.get("_shiradl_source") == "soundcloud"
		or domain == "soundcloud.com" or domain.endswith(".soundcloud.com")
	)
	if soundcloud:
		title = _first_text(info, "title", "track", "fulltitle")
		artist = _first_text(info, "artist", "uploader", "creator")
		album = _first_text(info, "playlist", "album")
	else:
		title, artist = _youtube_title_artist(info)
		album = _first_text(info, "album", "playlist")

	if preserve_title:
		title = _first_text(info, "title", "fulltitle", "track") or title
	else:
		title = clean_title(title)
	title = title or "Unknown Track"
	artist = artist or "Unknown Artist"
	track = _positive_int(info.get("playlist_index") if soundcloud else info.get("track_number"))
	total = _positive_int(info.get("n_entries") if soundcloud else info.get("track_total"))
	md: Tags = {
		"title": title,
		"artist": artist,
		"album": album or f"{title} (Single)",
		"albumartist": _first_text(info, "album_artist", "albumartist") or artist,
		"track": track,
		"tracktotal": max(track, total),
		"cover_url": get_youtube_maxres_thumbnail(info),
	}
	if not album:
		md["comments"] = TIGER_SINGLE
	year, date = get_year(info)
	if year:
		md["year"] = year
	if date:
		md["date"] = date
	if info.get("disc_number") or info.get("disc"):
		md["disc"] = _positive_int(info.get("disc_number") or info.get("disc"))
	if info.get("disc_total") or info.get("disctotal"):
		md["disctotal"] = _positive_int(info.get("disc_total") or info.get("disctotal"))
	if fetch_cover:
		md["cover_bytes"] = prepare_cover(md, info, None, cover_format, cover_crop_method, 0, 94)
	return md


_PROMO = re.compile(
	r"[\[【「（]\s*(?:(?:official\s+)?(?:music\s+video|video|audio|lyric[s]?(?:\s+video)?)"
	r"|(?:full\s+)?hd|4k|out now|now on all platforms)\s*[\]】」）]"
	r"|\*(?:OUT NOW|NOW ON ALL PLATFORMS)\*",
	re.IGNORECASE,
)


def clean_title(title: str) -> str:
	"""Only strip recognized promotional text. Keep version labels and emoji."""
	return re.sub(r"\s+", " ", _PROMO.sub("", title)).strip() or title.strip()
