import json
import re
import shutil
import subprocess
from pathlib import Path

from yt_dlp import YoutubeDL
from ytmusicapi import YTMusic

from .metadata import clean_title, get_year
from .tagging import MV_SEPARATOR_VISUAL, Tags, get_cover


class Dl:
	def __init__(
		self,
		final_path: Path,
		temp_path: Path,
		cookies_location: Path,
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
		**kwargs,
	):

		self.ytmusic = YTMusic()
		self.final_path = final_path
		self.temp_path = temp_path
		self.cookies_location = cookies_location
		self.ffmpeg_location = ffmpeg_location
		self.itag = itag
		self.cover_size = cover_size
		self.cover_format = cover_format
		self.cover_quality = cover_quality
		self.template_folder = template_folder
		self.template_file = template_file
		self.exclude_tags = [i.lower() for i in exclude_tags.split(",")] if exclude_tags is not None else []
		self.truncate = None if truncate is not None and truncate < 4 else truncate
		self.encode_mp3 = encode_mp3

		self.dump_json = dump_json
		self.tags: Tags | None = None 
		self.default_ydl_opts = {"progress": True, "quiet": True, "no_warnings": True, "fixup": "never"}
		self.use_playlist_name = use_playlist_name

	@staticmethod
	def is_soundcloud(item: dict | str) -> bool:
		if isinstance(item, str):
			return "soundcloud.com" in item.lower()
		values = (
			item.get("_shiradl_source"),
			item.get("webpage_url_domain"),
			item.get("webpage_url"),
			item.get("original_url"),
			item.get("url"),
			item.get("extractor"),
			item.get("extractor_key"),
		)
		return any("soundcloud" in str(value).lower() for value in values if value)

	def get_ydl_extract_info(self, url) -> dict:
		ydl_opts: dict[str, str | bool] = {"quiet": True, "no_warnings": True, "extract_flat": True}
		if self.cookies_location is not None:
			ydl_opts["cookiefile"] = str(self.cookies_location)
		with YoutubeDL(ydl_opts) as ydl:
			info = ydl.extract_info(url, download=False)
			if info is None:
				raise Exception(f"Failed to extract info for {url}")
			return info

	def get_download_queue(self, url):
		download_queue = []
		ydl_extract_info: dict = self.get_ydl_extract_info(url)
		is_soundcloud = self.is_soundcloud(ydl_extract_info) or self.is_soundcloud(url)
		seen_urls = {url}
		while ydl_extract_info.get("_type") in ("url", "url_transparent") and not ydl_extract_info.get("id"):
			redirect_url = ydl_extract_info.get("url")
			if not redirect_url or redirect_url in seen_urls:
				raise Exception(f"Failed to resolve redirected URL {url}")
			seen_urls.add(redirect_url)
			ydl_extract_info = self.get_ydl_extract_info(redirect_url)
			is_soundcloud = is_soundcloud or self.is_soundcloud(ydl_extract_info) or self.is_soundcloud(redirect_url)

		if self.dump_json:
			# audio_formats = [ x for x in ydl_extract_info["formats"] if "acodec" in x and x["acodec"] != "none" ]
			# audio_formats = sorted(audio_formats, key = lambda x: x["quality"], reverse=True)

			f = open("info.json", "w", encoding="utf8")
			json.dump(ydl_extract_info, f, indent=4, ensure_ascii=False)
			f.close()

		if "MPREb_" in ydl_extract_info.get("webpage_url_basename", ""):
			ydl_extract_info = self.get_ydl_extract_info(ydl_extract_info["url"])

		entries = ydl_extract_info.get("entries")
		if entries is not None:
			entries = [entry for entry in entries if entry is not None]
			playlist_name = ydl_extract_info.get("title") or "Unknown Playlist"
			for index, entry in enumerate(entries, start=1):
				track = dict(entry)
				if is_soundcloud or self.is_soundcloud(track):
					track["_shiradl_source"] = "soundcloud"
					track["album"] = track.get("album") or playlist_name
				track["playlist"] = track.get("playlist") or playlist_name
				track["playlist_index"] = track.get("playlist_index") or index
				track["n_entries"] = track.get("n_entries") or len(entries)
				if self.use_playlist_name:
					track["_shiradl_playlist_name"] = playlist_name
				download_queue.append(track)
		else:
			track = dict(ydl_extract_info)
			if is_soundcloud:
				track["_shiradl_source"] = "soundcloud"
			download_queue.append(track)
		return download_queue

	def get_artist(self, artist_list):
		if len(artist_list) == 1:
			return artist_list[0]["name"]
		return ", ".join([i["name"] for i in artist_list][:-1]) + f' & {artist_list[-1]["name"]}'

	def get_ytmusic_watch_playlist(self, video_id, is_soundcloud = False):
		if is_soundcloud:
			return None

		try:
			ytmusic_watch_playlist = self.ytmusic.get_watch_playlist(video_id)
			if ytmusic_watch_playlist is None or isinstance(ytmusic_watch_playlist, str):
				return None
			first_track = ytmusic_watch_playlist["tracks"][0]
		except (KeyError, IndexError, TypeError):
			return None

		if not first_track["length"] and first_track.get("album"):
			raise Exception(f"Track is not available {video_id}")
		if not first_track.get("album"):
			return None
		return ytmusic_watch_playlist

	def search_track(self, title):
		return self.ytmusic.search(title, "songs")[0]["videoId"]
		
	def get_ytmusic_album(self, browse_id):
		return self.ytmusic.get_album(browse_id)

	def get_tags(self, ytmusic_watch_playlist, track: dict[str, str | int]) -> Tags:
		if self.tags is None:
			return self.__collect_tags(ytmusic_watch_playlist, track)
		else:
			return self.tags
		
	def __collect_tags(self, ytmusic_watch_playlist, track: dict[str, str | int]):
		"""collects tag information into self.tags"""
		if self.tags is not None:
			return self.tags
		
		video_id = ytmusic_watch_playlist["tracks"][0]["videoId"]
		ytmusic_album: dict = self.ytmusic.get_album(ytmusic_watch_playlist["tracks"][0]["album"]["id"])
		_year, _date = get_year(track, ytmusic_album)
		tags: Tags = {
			"title": clean_title(ytmusic_watch_playlist["tracks"][0]["title"]),
			"album": ytmusic_album["title"],
			"albumartist": self.get_artist(ytmusic_album["artists"]),
			"artist": self.get_artist(ytmusic_watch_playlist["tracks"][0]["artists"]),
			"comments": f"https://music.youtube.com/watch?v={video_id}",
			"track": 1,
			"tracktotal": ytmusic_album["trackCount"],
			"date": _date,
			"year": _year,
			"cover_url": f'{ytmusic_watch_playlist["tracks"][0]["thumbnail"][0]["url"].split("=")[0]}'
			+ f'=w{self.cover_size}-l{self.cover_quality}-{"rj" if self.cover_format == "jpg" else "rp"}'
		}

		for i, video in enumerate(self.get_ydl_extract_info(f'https://www.youtube.com/playlist?list={str(ytmusic_album["audioPlaylistId"])}')["entries"]):
			if video["id"] == video_id:
				tags["track"] = i + 1
				break
			if ytmusic_watch_playlist["lyrics"]:   
				lyrics_data = self.ytmusic.get_lyrics(ytmusic_watch_playlist["lyrics"])
				if lyrics_data is not None and "lyrics" in lyrics_data:
					tags["lyrics"] = lyrics_data["lyrics"]
			
		self.tags = tags
		return self.tags

	def get_sanizated_string(self, dirty_string, is_folder):
		dirty_string = re.sub(r'[\\/:*?"<>|;]', "_", dirty_string)
		if is_folder:
			dirty_string = dirty_string[: self.truncate]
			if dirty_string.endswith("."):
				dirty_string = dirty_string[:-1] + "_"
		else:
			if self.truncate is not None:
				dirty_string = dirty_string[: self.truncate - 4]
		return dirty_string.strip()

	def get_temp_location(self, song_id, is_soundcloud = False):
		if is_soundcloud:
			return self.temp_path / f"{song_id}.mp3"
		return self.temp_path / f"{song_id}.m4a"

	def get_fixed_location(self, song_id, is_soundcloud = False):
		if is_soundcloud or self.encode_mp3:
			return self.temp_path / f"{song_id}_fixed.mp3"
		return self.temp_path / f"{song_id}_fixed.m4a"

	def get_output_extension(self, is_soundcloud = False):
		if is_soundcloud or self.encode_mp3:
			return ".mp3"
		return ".m4a"

	def get_final_location(self, tags, extension = ".m4a", is_single = False, single_folders = False, playlist_name = None):
		final_location_folder = self.template_folder.split("/")
		final_location_file = self.template_file.split("/")

		if is_single and not single_folders and self.template_folder.endswith("/{album}"):
			folder = self.template_folder[:-8]
			if len(folder.strip()) == 0:
				folder = "./"
			final_location_folder = folder.split("/")
			if (self.template_file.startswith("{track:02d} ")):
				locfile = self.template_file[12:]
				final_location_file = "{title}".split("/") if locfile.strip() == "" else locfile.split("/")
		
		filename_safe_tags: dict[str, str] = {}
		for k, v in tags.items(): # join artists with & so filenames aren't like ['Artist1', 'Artist2'] but rather Artist1 & Artist2
			if isinstance(v, list):
				filename_safe_tags[k] = MV_SEPARATOR_VISUAL.join([ vv if isinstance(vv, str) else vv.decode("utf-8") for vv in v ])
			else:
				filename_safe_tags[k] = v

		# pprint(filename_safe_tags)

		final_location_folder = [self.get_sanizated_string(i.format(**filename_safe_tags), True) for i in final_location_folder]
		final_location_file = [self.get_sanizated_string(i.format(**filename_safe_tags), True) for i in final_location_file[:-1]] + [
			self.get_sanizated_string(final_location_file[-1].format(**filename_safe_tags), False) + extension
		]
		base_path = self.final_path
		if playlist_name:
			base_path = base_path / self.get_sanizated_string(playlist_name, True)
		return base_path.joinpath(*final_location_folder).joinpath(*final_location_file)

	def get_cover_location(self, final_location):
		return final_location.parent / f"Cover.{self.cover_format}"

	def stub_download(self, temp_location: Path, is_soundcloud = False):
		"""Create a minimal silent audio stub for metadata-only testing."""
		temp_location.parent.mkdir(parents=True, exist_ok=True)
		codec = "libmp3lame" if is_soundcloud else "aac"
		subprocess.run(
			[
				str(self.ffmpeg_location), "-loglevel", "error",
				"-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
				"-t", "0.1", "-c:a", codec, str(temp_location),
			],
			check=True,
		)

	def download(self, video_id, temp_location):
		ydl_opts = {**self.default_ydl_opts, "format": self.itag, "outtmpl": str(temp_location)}

		if self.cookies_location is not None:
			ydl_opts["cookiefile"] = str(self.cookies_location)
		with YoutubeDL(ydl_opts) as ydl:
			ydl.download("music.youtube.com/watch?v=" + video_id)

	def download_soundcloud(self, url, temp_location):
		# opus is obviously a better format, however:
		# it's debatable whether soundcloud's mp3 is better than their opus
		# because they might just use lower quality audio for opus (there have been complaints)
		# this can be possibly later changed, for now we'll stick to mp3
		ydl_opts = {**self.default_ydl_opts, "format": "bestaudio[ext=mp3]/bestaudio", "outtmpl": str(temp_location)}

		if self.cookies_location is not None:
			ydl_opts["cookiefile"] = str(self.cookies_location)
		with YoutubeDL(ydl_opts) as ydl:
			ydl.download(url)

	def download_souncloud(self, url, temp_location):
		"""Backward-compatible alias for the old misspelled method name."""
		self.download_soundcloud(url, temp_location)

	def fixup(self, temp_location, fixed_location, is_soundcloud = False):
		fixup = [self.ffmpeg_location, "-loglevel", "error", "-i", temp_location]
		codec = self.get_audio_codec(temp_location)
		if (self.encode_mp3 and not is_soundcloud) or (is_soundcloud and codec != "mp3"):
			subprocess.run([*fixup, "-vn", "-c:a", "libmp3lame", "-b:a", "320k", fixed_location], check=True)
			return
		if is_soundcloud:
			subprocess.run([*fixup, "-vn", "-c", "copy", fixed_location], check=True)
			return
		if codec == "opus":
			fixup.extend(["-f", "mp4"])
		subprocess.run([*fixup, "-movflags", "+faststart", "-c", "copy", fixed_location], check=True)	

	def move_to_final_location(self, fixed_location, final_location):
		final_location.parent.mkdir(parents=True, exist_ok=True)
		shutil.move(fixed_location, final_location)

	def save_cover(self, tags, cover_location):
		with open(cover_location, "wb") as f:
			f.write(get_cover(tags["cover_url"]))

	def cleanup(self):
		shutil.rmtree(self.temp_path)

	def get_audio_codec(self, file_path):
		"""Use ffprobe to extract the audio codec of the given file."""
		# TODO make sure ffprobe is in path as well? otherwise just allow pre-determined codecs like before this MR
		cmd = [
			"ffprobe",
			"-v", "error",
			"-select_streams", "a:0",
			"-show_entries", "stream=codec_name",
			"-of", "json",
			str(file_path)
		]
		# Run ffprobe and parse output
		result = subprocess.run(cmd, capture_output=True, text=True, check=True)
		codec_info = json.loads(result.stdout)
		# Extract and return codec name
		return codec_info["streams"][0]["codec_name"]
