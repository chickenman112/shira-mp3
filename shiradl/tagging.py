from __future__ import annotations

import logging
import re
from io import BytesIO
from itertools import islice
from pathlib import Path
from statistics import mean, stdev
from typing import Iterator, NotRequired, TypedDict
from urllib.parse import unquote, urlsplit

from dateutil import parser
from mediafile import Image as MFImage
from mediafile import ImageType, MediaFile
from PIL import Image, ImageOps
from requests_cache import CachedSession

MV_SEPARATOR = "/"
MV_SEPARATOR_VISUAL = " & "
req = CachedSession("shira_requests_cache", expire_after=3600, use_cache_dir=True)
logger = logging.getLogger(__name__)


class Tags(TypedDict):
	title: str
	album: str
	artist: str | list[str]
	albumartist: str | list[str]
	track: int
	tracktotal: int
	year: NotRequired[str]
	date: NotRequired[str]
	disc: NotRequired[int]
	disctotal: NotRequired[int]
	cover_url: NotRequired[str]
	cover_bytes: NotRequired[bytes | None]
	rating: NotRequired[int]
	comments: NotRequired[str]
	lyrics: NotRequired[str]
	shiradl_source: NotRequired[str]


def metadata_applier(
	tags: Tags, fixed_location: Path, exclude_tags: list[str], fallback_mv=True, *, id3v23=False,
):
	"""Write prepared tags. No artwork requests or other network I/O happen here."""
	handle = MediaFile(fixed_location, id3v23=id3v23)
	handle.delete()
	for key, value in tags.items():
		if key in exclude_tags or key in ("cover_url", "cover_bytes", "disc", "disctotal") or value is None:
			continue
		if key == "year" and not re.fullmatch(r"\d{4}", str(value)):
			continue
		if key == "date":
			# isoparse would silently turn a bare year into January 1.
			if not re.match(r"^(?:\d{8}|\d{4}-\d{2}-\d{2})(?:$|[T ])", str(value)):
				continue
			try:
				value = parser.isoparse(str(value)).date()
			except (ValueError, OverflowError):
				continue
		if isinstance(value, list):
			if fallback_mv and key in ("artist", "albumartist"):
				setattr(handle, key, MV_SEPARATOR.join(value))
			else:
				setattr(handle, f"{key}s", value)
		else:
			setattr(handle, key, value)

	if "cover" not in exclude_tags and (cover := tags.get("cover_bytes")):
		handle.images = [MFImage(data=cover, desc="Cover", type=ImageType.front)]
	disc = tags.get("disc") or 1
	if "disc" not in exclude_tags:
		handle.disc = disc
	if "disctotal" not in exclude_tags:
		handle.disctotal = tags.get("disctotal") or disc
	handle.save()


def cover_urls(info: dict, preferred: str | None = None) -> Iterator[str]:
	"""Try high-resolution images first and retain a plain thumbnail as fallback."""
	thumbs = info.get("thumbnails")
	urls = [
		item["url"] for item in reversed(thumbs if isinstance(thumbs, (list, tuple)) else [])
		if isinstance(item, dict) and isinstance(item.get("url"), str)
	]
	best = next((url for url in urls if "/maxresdefault." in url), None)
	candidates = [preferred, best, info.get("thumbnail"), *urls]
	seen = set()
	for url in candidates:
		if isinstance(url, str) and url.startswith(("https://", "http://")) and url not in seen:
			seen.add(url)
			yield url


def get_cover(url: str) -> bytes | None:
	"""Try a single thumbnail twice at most, retrying only transient failures."""
	for _ in range(2):
		try:
			response = req.get(url, timeout=(3, 5))
			if 200 <= response.status_code < 300:
				return response.content
			if response.status_code not in (408, 429, 500, 502, 503, 504):
				return None
		except OSError:
			# requests.RequestException inherits OSError.
			continue
		except ValueError:
			return None
	return None


def get_cover_local(file_path: Path, id_or_url: str, is_soundcloud: bool) -> bytes | None:
	"""Read a supplied file or locate artwork named after a video ID or track slug."""
	try:
		if file_path.is_file():
			return file_path.read_bytes()
		if file_path.is_dir():
			stem = id_or_url
			if is_soundcloud:
				stem = unquote(urlsplit(id_or_url).path.rstrip("/").rsplit("/", 1)[-1])
			for fp in file_path.iterdir():
				if fp.stem == stem and fp.suffix.lower() in {".jpg", ".jpeg", ".png"} and fp.is_file():
					return fp.read_bytes()
	except (OSError, ValueError):
		logger.warning("Local cover is unreadable. Continuing without that image.")
	return None


def sample_image_corners(rgb_image, width, height, border_offset=50):
	"""Scale the inset down for small or very narrow thumbnails."""
	x, y = min(border_offset, width // 8), min(border_offset, height // 8)
	return [rgb_image.getpixel((i, j)) for i in (x, width - 1 - x) for j in (y, height - 1 - y)]


def determine_image_crop(image: Image.Image):
	"""Choose crop for uniform edges, padding when it preserves more artwork."""
	sample = image.convert("RGB")
	sample.thumbnail((512, 512))
	colors = sample_image_corners(sample, *sample.size)
	deviations = [stdev(channel) for channel in zip(*colors)]
	corners = sample_image_corners(sample, *sample.size, 0)
	fill = corners[0] if len(set(corners)) == 1 else None
	method = "crop" if mean(deviations) < 10 and max(deviations) < 15 else "pad"
	return method, fill


def _encode_cover(data: bytes, fmt: str, crop: str, size: int, quality: int) -> bytes:
	with Image.open(BytesIO(data)) as source:
		if source.width * source.height > 36_000_000:
			raise ValueError("Cover exceeds the image size limit")
		image = ImageOps.exif_transpose(source).convert("RGBA")
	if image.width != image.height:
		fill = None
		if crop == "auto":
			crop, fill = determine_image_crop(image)
		if crop == "crop":
			side = min(image.size)
			x, y = (image.width - side) // 2, (image.height - side) // 2
			image = image.crop((x, y, x + side, y + side))
		else:
			side = max(image.size)
			if size:
				side = min(size, side)
			fill = fill or image.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
			image = ImageOps.pad(image, (side, side), color=fill)
	if size and image.width > size:
		image.thumbnail((size, size), Image.Resampling.LANCZOS)
	output = BytesIO()
	if fmt.lower() in ("jpg", "jpeg"):
		rgb = Image.new("RGB", image.size, "white")
		rgb.paste(image, mask=image.getchannel("A"))
		rgb.save(output, format="JPEG", quality=quality)
	else:
		image.save(output, format="PNG")
	return output.getvalue()


def prepare_cover(
	tags: Tags, info: dict, local_bytes: bytes | None, cover_format: str, cover_crop: str,
	cover_size: int, cover_quality: int,
) -> bytes | None:
	"""Prepare one image for both the embedded tag and optional sidecar."""
	def candidates():
		if local_bytes:
			yield local_bytes
		if tags.get("cover_bytes"):
			yield tags["cover_bytes"]
		for url in islice(cover_urls(info, tags.get("cover_url")), 4):
			yield get_cover(url)

	for data in candidates():
		if not data:
			continue
		try:
			return _encode_cover(data, cover_format, cover_crop, cover_size, cover_quality)
		except (OSError, ValueError, SyntaxError, EOFError, OverflowError, Image.DecompressionBombError):
			logger.debug("Ignoring invalid cover image", exc_info=True)
	return None


def get_1x1_cover(url: str, temp_location: Path, uniqueid: str, cover_format="JPEG", cover_crop_method="auto"):
	"""Retain the single-URL interface for callers using older releases."""
	return prepare_cover({"cover_url": url}, {}, None, cover_format, cover_crop_method, 0, 94)
