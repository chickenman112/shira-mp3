import json
import logging
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError
from ytmusicapi import YTMusic
from ytmusicapi.exceptions import YTMusicError

from .metadata import clean_title, get_year
from .tagging import MV_SEPARATOR_VISUAL, Tags

logger = logging.getLogger(__name__)
_METADATA_ERRORS = (
	YTMusicError, OSError, DownloadError,
	AttributeError, IndexError, KeyError, TypeError, ValueError,
)
_WINDOWS_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])", re.I)


def _on_domain(url: str, domain: str) -> bool:
	try:
		parsed = urlsplit(url if "://" in url or url.startswith("//") else "//" + url)
		host = (parsed.hostname or "").rstrip(".")
	except ValueError:
		return False
	return host == domain or host.endswith("." + domain)


def _watch_link(url: str) -> bool:
	"""Allow dedicated playlist links through even in single-video mode."""
	if _on_domain(url, "youtu.be"):
		return True
	if not _on_domain(url, "youtube.com"):
		return False
	parsed = urlsplit(url if "://" in url else "//" + url.lstrip("/"))
	return bool(parse_qs(parsed.query).get("v")) or parsed.path.startswith(("/shorts/", "/live/", "/embed/"))


def _positive(value) -> int:
	try:
		return max(int(value), 0)
	except (TypeError, ValueError, OverflowError):
		return 0


def _safe_component(value: str, limit: int) -> str:
	"""Keep a Windows path component within its UTF-16 length limit."""
	value = re.sub(r'[\\/:*?"<>|;\x00-\x1f\ud800-\udfff]', "_", value).strip().rstrip(". ")
	value = value.encode("utf-16-le")[:limit * 2].decode("utf-16-le", "ignore").rstrip(". ")
	if _WINDOWS_DEVICE.fullmatch(value.partition(".")[0].rstrip()):
		value = ("_" + value).encode("utf-16-le")[:limit * 2].decode("utf-16-le", "ignore").rstrip(". ")
	return value or "_"


class Dl:
	def __init__(
		self,
		final_path: Path,
		temp_path: Path,
		cookies_location: Path | None,
		ffmpeg_location: Path,
		itag: str,
		cover_size: int,
		cover_format: str,
		cover_quality: int,
		template_folder: str,
		template_file: str,
		exclude_tags: str | None,
		truncate: int,
		encode_mp3: bool = False,
		dump_json: bool = False,
		use_playlist_name: bool = False,
		playlist: bool = False,
		preserve_title: bool = False,
		mp3_bitrate: int = 320,
		**kwargs,
	):

		self.ytmusic = YTMusic()
		self.final_path = final_path
		self.temp_path = temp_path
		self.cookies_location = cookies_location
		self.ffmpeg_location = ffmpeg_location
		self.ffprobe_location: str | None = None
		self.itag = itag
		self.cover_size = cover_size
		self.cover_format = cover_format
		self.cover_quality = cover_quality
		self.template_folder = template_folder
		self.template_file = template_file
		self.exclude_tags = [i.strip().lower() for i in (exclude_tags or "").split(",") if i.strip()]
		self.truncate = min(255, max(5, truncate or 255))
		self.encode_mp3 = encode_mp3
		self.playlist = playlist
		self.unavailable = 0
		self.preserve_title = preserve_title
		if mp3_bitrate not in (192, 256, 320):
			raise ValueError("MP3 bitrate must be 192, 256 or 320 kbps")
		self.mp3_bitrate = mp3_bitrate
		self._albums: dict[str, tuple[dict, dict[str, int]]] = {}
		self.default_ydl_opts = {
			"quiet": True, "no_warnings": True, "socket_timeout": 30,
			"retries": 3, "extractor_retries": 2, "fixup": "never",
		}
		if self.cookies_location is not None:
			self.default_ydl_opts["cookiefile"] = str(self.cookies_location)
		if str(ffmpeg_location) != "ffmpeg":
			self.default_ydl_opts["ffmpeg_location"] = shutil.which(str(ffmpeg_location)) or str(ffmpeg_location)
		self.use_playlist_name = use_playlist_name

	@staticmethod
	def is_soundcloud(item: dict | str) -> bool:
		if isinstance(item, str):
			return _on_domain(item, "soundcloud.com")
		if item.get("_shiradl_source") == "soundcloud":
			return True
		for key in ("extractor", "extractor_key", "ie_key"):
			identity = str(item.get(key) or "").lower().partition(":")[0]
			if identity in {"soundcloud", "soundcloudset", "soundcloudplaylist", "soundclouduser", "soundcloudembed"}:
				return True
			if identity in {"youtube", "youtubetab", "youtubeplaylist"}:
				return False
		return any(
			_on_domain(item[key], "soundcloud.com")
			for key in ("webpage_url_domain", "webpage_url", "original_url", "url")
			if isinstance(item.get(key), str)
		)

	def get_ydl_extract_info(self, url) -> dict:
		ydl_opts = {
			**self.default_ydl_opts, "extract_flat": "in_playlist",
			"noplaylist": not self.playlist and _watch_link(url),
		}
		with YoutubeDL(ydl_opts) as ydl:
			info = ydl.extract_info(url, download=False)
			if info is None:
				raise ValueError("Failed to extract track information")
			return info

	def get_download_queue(self, url):
		self.unavailable = 0
		info = self.get_ydl_extract_info(url)
		is_soundcloud = self.is_soundcloud(info) or self.is_soundcloud(url)
		seen_urls = {url}
		while info.get("_type") in ("url", "url_transparent"):
			redirect_url = info.get("url")
			if not redirect_url or redirect_url in seen_urls or len(seen_urls) >= 10:
				raise ValueError("Unable to resolve redirected track or playlist link")
			seen_urls.add(redirect_url)
			info = self.get_ydl_extract_info(redirect_url)
			is_soundcloud = is_soundcloud or self.is_soundcloud(info) or self.is_soundcloud(redirect_url)

		if "MPREb_" in (info.get("webpage_url_basename") or "") and info.get("url") and "entries" not in info:
			info = self.get_ydl_extract_info(info["url"])

		if info.get("entries") is None:
			track = dict(info)
			if is_soundcloud:
				track["_shiradl_source"] = "soundcloud"
			return [track]

		entries = list(info["entries"])
		playlist_name = info.get("title") or "Unknown Playlist"
		total = max(len(entries), _positive(info.get("playlist_count")), _positive(info.get("n_entries")))
		queue = []
		for index, entry in enumerate(entries, start=1):
			if not isinstance(entry, dict) or not entry.get("id"):
				self.unavailable += 1
				logger.warning("Skipping unavailable playlist entry %d", index)
				continue
			track = dict(entry)
			if is_soundcloud or self.is_soundcloud(track):
				track["_shiradl_source"] = "soundcloud"
				track["album"] = track.get("album") or playlist_name
			track["playlist"] = track.get("playlist") or playlist_name
			track["playlist_index"] = _positive(track.get("playlist_index")) or index
			total = max(total, track["playlist_index"], _positive(track.get("n_entries")))
			if self.use_playlist_name:
				track["_shiradl_playlist_name"] = playlist_name
			queue.append(track)
		for track in queue:
			track["n_entries"] = total
		return queue

	@staticmethod
	def get_artist(artist_list):
		names = [a["name"] for a in artist_list if isinstance(a, dict) and isinstance(a.get("name"), str) and a["name"].strip()]
		if not names:
			raise ValueError("Missing artist credit")
		return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " & " + names[-1]

	def get_ytmusic_watch_playlist(self, video_id, is_soundcloud=False):
		if is_soundcloud:
			return None
		try:
			watch = self.ytmusic.get_watch_playlist(video_id)
			first = watch["tracks"][0]
			if not first.get("length") or not (first.get("album") or {}).get("id"):
				return None
			return watch
		except _METADATA_ERRORS:
			logger.debug("YouTube Music watch data unavailable, using extractor metadata", exc_info=True)
			return None

	def search_track(self, title):
		return self.ytmusic.search(title, "songs")[0]["videoId"]

	def get_ytmusic_album(self, browse_id):
		return self.ytmusic.get_album(browse_id)

	def _album_with_positions(self, browse_id: str) -> tuple[dict, dict[str, int]]:
		if browse_id not in self._albums:
			album = self.get_ytmusic_album(browse_id)
			if not isinstance(album.get("title"), str) or not album["title"].strip() or not album.get("artists"):
				raise ValueError("Missing album details")
			if album.get("audioPlaylistId"):
				url = f'https://www.youtube.com/playlist?list={album["audioPlaylistId"]}'
				entries = self.get_ydl_extract_info(url).get("entries") or album.get("tracks")
			else:
				entries = album.get("tracks")
			positions = {}
			for index, entry in enumerate(entries or (), start=1):
				if isinstance(entry, dict) and (track_id := entry.get("id") or entry.get("videoId")):
					positions.setdefault(track_id, _positive(entry.get("playlist_index")) or index)
			self._albums[browse_id] = album, positions
		return self._albums[browse_id]

	def get_tags(self, ytmusic_watch_playlist, track: dict) -> Tags | None:
		"""Build fresh track tags, reusing only the album and its track positions."""
		try:
			song = ytmusic_watch_playlist["tracks"][0]
			video_id = song["videoId"]
			raw_title = song["title"]
			if not isinstance(video_id, str) or not video_id or not isinstance(raw_title, str) or not raw_title.strip():
				return None
			album, positions = self._album_with_positions(song["album"]["id"])
			number = positions.get(video_id) or _positive(track.get("track_number")) or 1
			total = max(number, _positive(album.get("trackCount")), len(positions))
			tags: Tags = {
				"title": raw_title if self.preserve_title else clean_title(raw_title) or raw_title,
				"album": album["title"],
				"albumartist": self.get_artist(album["artists"]),
				"artist": self.get_artist(song["artists"]),
				"comments": f"https://music.youtube.com/watch?v={video_id}",
				"track": number,
				"tracktotal": total,
				"cover_url": "",
			}
			year, date = get_year(track, album)
			if year:
				tags["year"] = year
			if date:
				tags["date"] = date
			for key, alias in (("disc", "disc_number"), ("disctotal", "disc_total")):
				for source in (track, song, album):
					value = _positive(source.get(alias) or source.get(key))
					if value:
						tags[key] = value
						break
		except _METADATA_ERRORS:
			logger.debug("YouTube Music album data unavailable, using extractor metadata", exc_info=True)
			return None

		images = song.get("thumbnail") or album.get("thumbnails")
		for image in images if isinstance(images, list) else ():
			if isinstance(image, dict) and isinstance(image.get("url"), str) and image["url"]:
				original = image["url"]
				if self.cover_size and _on_domain(original, "googleusercontent.com"):
					fmt = "rj" if self.cover_format == "jpg" else "rp"
					original = f'{original.split("=")[0]}=w{self.cover_size}-l{self.cover_quality}-{fmt}'
				tags["cover_url"] = original
				break
		lyrics_id = ytmusic_watch_playlist.get("lyrics")
		if lyrics_id and "lyrics" not in self.exclude_tags:
			try:
				data = self.ytmusic.get_lyrics(lyrics_id)
				if isinstance(data, dict) and data.get("lyrics"):
					tags["lyrics"] = data["lyrics"]
			except _METADATA_ERRORS:
				logger.debug("Lyrics unavailable for %s", video_id, exc_info=True)
		return tags

	def get_sanizated_string(self, dirty_string, is_folder):
		return _safe_component(dirty_string, self.truncate if is_folder else self.truncate - 4)

	def get_temp_location(self, song_id, is_soundcloud=False):
		extension = ".mp3" if is_soundcloud else ".m4a"
		return self.temp_path / (_safe_component(str(song_id), 240) + extension)

	def get_fixed_location(self, song_id, is_soundcloud=False):
		return self.temp_path / (_safe_component(str(song_id), 240) + "_fixed" + self.get_output_extension(is_soundcloud))

	def get_output_extension(self, is_soundcloud=False):
		return ".mp3" if is_soundcloud or self.encode_mp3 else ".m4a"

	def get_final_location(self, tags, extension=".m4a", is_single=False, single_folders=False, playlist_name=None):
		folder = self.template_folder
		filename = self.template_file
		if is_single and not single_folders and folder.endswith("/{album}"):
			folder = folder.removesuffix("/{album}")
			filename = filename.removeprefix("{track:02d} ") or "{title}"

		fields = {"year": "", "date": "", "disc": 1, "disctotal": 1}
		for key, value in tags.items():
			if isinstance(value, list):
				value = MV_SEPARATOR_VISUAL.join(v.decode("utf-8") if isinstance(v, bytes) else str(v) for v in value)
			fields[key] = value

		*subfolders, stem = filename.split("/")
		base = self.final_path
		if playlist_name:
			base /= _safe_component(playlist_name, self.truncate)
		for part in [*folder.split("/"), *subfolders]:
			if part and part != ".":
				base /= _safe_component(part.format(**fields), self.truncate)
		return base / (_safe_component(stem.format(**fields), self.truncate - len(extension)) + extension)

	def get_cover_location(self, final_location):
		return final_location.parent / f"Cover.{self.cover_format}"

	def stub_download(self, temp_location: Path, is_soundcloud=False):
		"""Create a minimal silent audio stub for metadata-only testing."""
		temp_location.parent.mkdir(parents=True, exist_ok=True)
		codec = "libmp3lame" if is_soundcloud else "aac"
		subprocess.run(
			[
				str(self.ffmpeg_location), "-nostdin", "-loglevel", "error",
				"-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
				"-t", "0.1", "-c:a", codec, str(temp_location),
			],
			check=True,
		)

	def download(self, video_id, temp_location):
		ydl_opts = {**self.default_ydl_opts, "format": self.itag, "outtmpl": str(temp_location), "noplaylist": True}
		with YoutubeDL(ydl_opts) as ydl:
			ydl.download("https://music.youtube.com/watch?v=" + video_id)

	def download_soundcloud(self, url, temp_location):
		# Prefer a native MP3 so the audio stream can be copied losslessly.
		ydl_opts = {**self.default_ydl_opts, "format": "bestaudio[ext=mp3]/bestaudio", "outtmpl": str(temp_location)}
		with YoutubeDL(ydl_opts) as ydl:
			ydl.download(url)

	def download_souncloud(self, url, temp_location):
		"""Backward-compatible alias for the old misspelled method name."""
		self.download_soundcloud(url, temp_location)

	def fixup(self, temp_location, fixed_location, is_soundcloud=False):
		fixup = [self.ffmpeg_location, "-nostdin", "-loglevel", "error", "-i", temp_location, "-vn"]
		# YouTube MP3 always transcodes. Other modes inspect the input first.
		codec = None if self.encode_mp3 and not is_soundcloud else self.get_audio_codec(temp_location)
		if codec is None or (is_soundcloud and codec != "mp3"):
			fixup.extend(["-c:a", "libmp3lame", "-b:a", f"{self.mp3_bitrate}k"])
		else:
			if not is_soundcloud:
				if codec == "opus":
					fixup.extend(["-f", "mp4"])
				fixup.extend(["-movflags", "+faststart"])
			fixup.extend(["-c", "copy"])
		subprocess.run([*fixup, fixed_location], check=True)

	def require_ffprobe(self) -> str:
		"""Prefer the probe packaged with the chosen FFmpeg binary."""
		if self.ffprobe_location is None:
			ffmpeg = Path(shutil.which(str(self.ffmpeg_location)) or self.ffmpeg_location)
			sibling = ffmpeg.with_name("ffprobe" + ffmpeg.suffix)
			self.ffprobe_location = shutil.which(str(sibling)) or shutil.which("ffprobe")
			if self.ffprobe_location is None:
				raise FileNotFoundError("FFprobe is required for this format. Install it alongside FFmpeg or on PATH.")
		return self.ffprobe_location

	def get_audio_codec(self, file_path):
		cmd = [
			self.require_ffprobe(), "-v", "error", "-select_streams", "a:0",
			"-show_entries", "stream=codec_name", "-of", "json", str(file_path),
		]
		result = subprocess.run(cmd, capture_output=True, text=True, check=True)
		streams = json.loads(result.stdout).get("streams")
		if not streams or not streams[0].get("codec_name"):
			raise ValueError(f"No usable audio stream in {file_path}")
		return streams[0]["codec_name"]
