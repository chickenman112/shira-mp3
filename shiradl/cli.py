import json
import logging
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

import click

from .dl import Dl
from .metadata import TIGER_SINGLE, smart_metadata
from .musicbrainz import musicbrainz_enrich_tags
from .output import SOURCE_FIELD, destination, preview_folder, publish
from .tagging import get_cover_local, metadata_applier, prepare_cover

logger = logging.getLogger(__name__)

logging.basicConfig(
	format="[%(levelname)-8s %(asctime)s] %(message)s",
	datefmt="%H:%M:%S",
)

EXCLUDED_PARAMS = ("urls", "config_location", "url_txt", "no_config_file", "version", "help", "dump_info")


def no_config_callback(ctx: click.Context, param: click.Parameter, no_config_file: bool):
	if no_config_file:
		return True
	location = ctx.params["config_location"]
	try:
		if not location.exists():
			location.parent.mkdir(parents=True, exist_ok=True)
			defaults = {p.name: p.get_default(ctx) for p in ctx.command.params if p.name not in EXCLUDED_PARAMS}
			try:
				with location.open("x", encoding="utf-8") as f:
					json.dump(defaults, f, indent=4, default=str)
			except FileExistsError:
				pass
		with location.open(encoding="utf-8-sig") as f:
			config = json.load(f)
	except (OSError, ValueError) as exc:
		raise click.ClickException(f"Cannot read {location} ({exc})") from exc
	if not isinstance(config, dict):
		raise click.ClickException(f"Expected a JSON object in {location}")
	for option in ctx.command.params:
		key = option.name
		if key in EXCLUDED_PARAMS or config.get(key) is None:
			continue
		if ctx.get_parameter_source(key) != click.core.ParameterSource.COMMANDLINE:
			ctx.params[key] = option.type_cast_value(ctx, config[key])
	return False


@click.command()
@click.argument("urls", nargs=-1, type=str, required=True)
@click.option("--final-path", "-f", type=Path, default="./YouTube Music", help="Path where the downloaded files will be saved.")
@click.option("--temp-path", "-t", type=Path, default="./temp", help="Parent for private per-track working directories.")
@click.option("--cookies-location", "-c", type=Path, default=None, help="Location of the cookies file.")
@click.option("--ffmpeg-location", type=Path, default="ffmpeg", help="Location of the FFmpeg binary.")
@click.option("--config-location", type=Path, default=Path.home() / ".shiradl" / "config.json", help="Location of the config file.")
@click.option("--itag", "-i", type=str, default="140", help="Itag (audio quality).")
@click.option("--cover-size", type=click.IntRange(0, 16383), default=1200, help="Size of the cover.")
@click.option("--cover-format", type=click.Choice(["jpg", "png"]), default="jpg", help="Format of the cover.")
@click.option("--cover-quality", type=click.IntRange(1, 100), default=94, help="JPEG quality of the cover.")
@click.option("--cover-img", type=Path, default=None, help="Path to image or folder of images named video/song id")
@click.option("--cover-crop", type=click.Choice(["auto", "crop", "pad"]), default="auto", help="'crop' takes a 1:1 square from the center, pad always pads top & bottom")
@click.option("--template-folder", type=str, default="{albumartist}/{album}", help="Template of the album folders as a format string.")
@click.option("--template-file", type=str, default="{track:02d} {title}", help="Template of the song files as a format string.")
@click.option("--exclude-tags", "-e", type=str, default=None, help="List of tags to exclude from file tagging separated by commas without spaces.")
@click.option("--truncate", type=int, default=60, help="Maximum filename length including extension (5-255, 0 for 255).")
@click.option("--log-level", "-l", type=click.Choice(["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]), default="INFO", help="Log level.")
@click.option("--save-cover", "-s", is_flag=True, help="Save cover as a separate file.")
@click.option("--overwrite", "-o", is_flag=True, help="Replace matching tracks and requested sidecar covers.")
@click.option("--print-exceptions", "-p", is_flag=True, help="Print exceptions.")
@click.option("--url-txt", "-u", is_flag=True, help="Read URLs as location of text files containing URLs.")
@click.option("--no-config-file", "-n", is_flag=True, callback=no_config_callback, help="Don't use the config file.")
@click.option("--single-folder", "-w", is_flag=True, help="Wrap singles in their own folder instead of placing them directly into artist's folder.")
@click.option("--use-playlist-name", type=bool, is_flag=True, help="Uses the playlist name in the final location when downloading a playlist.")
@click.option("--encode-mp3/--no-encode-mp3", default=True, help="Transcode YouTube to MP3 or keep M4A for this run.")
@click.option("--mp3-bitrate", type=click.Choice([192, 256, 320]), default=None, help="MP3 transcode rate in kbps (default 320, iPod 192).")
@click.option("--ipod/--no-ipod", default=False, help="Use MP3, ID3v2.3 and JPEG artwork up to 600 pixels.")
@click.option("--id3v23/--no-id3v23", default=None, help="Write MP3 tags as ID3v2.3 or ID3v2.4.")
@click.option("--playlist/--no-playlist", default=False, help="Expand a YouTube watch link with a list parameter. Dedicated playlists always expand.")
@click.option("--preserve-title", is_flag=True, help="Keep the source title instead of cleaning or replacing it.")
@click.option("--dump-info", type=Path, default=None, help="Write a unique queue summary without titles, URLs or credentials to this directory.")
@click.option("--no-download", is_flag=True, help="Write silent previews to a separate sibling directory. Incompatible with --overwrite.")
@click.version_option(package_name="shiradl")
@click.help_option("-h", "--help")
def cli(
	urls: tuple[str, ...],
	final_path: Path,
	temp_path: Path,
	cookies_location: Path | None,
	ffmpeg_location: Path,
	config_location: Path,
	itag: str,
	cover_size: int,
	cover_format: str,
	cover_quality: int,
	cover_img: Path | None,
	cover_crop: str,
	template_folder: str,
	template_file: str,
	exclude_tags: str | None,
	truncate: int,
	log_level: str,
	save_cover: bool,
	overwrite: bool,
	print_exceptions: bool,
	url_txt: bool,
	no_config_file: bool,
	single_folder: bool,
	use_playlist_name: bool,
	encode_mp3: bool,
	dump_info: Path | None,
	no_download: bool,
	mp3_bitrate: int | None,
	ipod: bool,
	id3v23: bool | None,
	playlist: bool,
	preserve_title: bool,
):
	logging.getLogger("shiradl").setLevel(log_level)
	if no_download and overwrite:
		raise click.UsageError("--no-download cannot be combined with --overwrite")
	if truncate and not 5 <= truncate <= 255:
		raise click.UsageError("--truncate must be 0 or between 5 and 255")
	if not shutil.which(str(ffmpeg_location)):
		raise click.ClickException(f'FFmpeg not found at "{ffmpeg_location}"')
	if cookies_location is not None and not cookies_location.is_file():
		raise click.ClickException(f'Cookies file not found at "{cookies_location}"')
	if ipod:
		ctx = click.get_current_context()
		if not encode_mp3 and ctx.get_parameter_source("encode_mp3") == click.core.ParameterSource.COMMANDLINE:
			if ctx.get_parameter_source("ipod") == click.core.ParameterSource.COMMANDLINE:
				raise click.UsageError("--ipod and --no-encode-mp3 are incompatible")
			ipod = False
		else:
			encode_mp3 = True
			cover_format = "jpg"
			cover_size = min(cover_size or 600, 600)
	if no_download:
		final_path = preview_folder(final_path)
		click.echo(f"Preview folder: {final_path}", err=True)
	dl = Dl(
		final_path, temp_path, cookies_location, ffmpeg_location, itag,
		cover_size, cover_format, cover_quality, template_folder, template_file, exclude_tags,
		truncate, encode_mp3=encode_mp3, use_playlist_name=use_playlist_name,
		playlist=playlist, preserve_title=preserve_title, mp3_bitrate=mp3_bitrate or (192 if ipod else 320),
	)
	options = TrackOptions(
		temp_path, no_download, overwrite, single_folder, save_cover, cover_img, cover_crop,
		ipod if id3v23 is None else id3v23, preserve_title,
	)
	failures = []
	if url_txt:
		lines = []
		for file in urls:
			try:
				for line in Path(file).read_text(encoding="utf-8-sig").splitlines():
					if line.strip() and not line.lstrip().startswith("#"):
						lines.append(line.strip())
			except (OSError, UnicodeError) as exc:
				failures.append(file)
				logger.error("Cannot read %s (%s)", file, exc)
		urls = tuple(lines)
		if not urls:
			raise click.ClickException("No URL inputs were readable")
	saved = skipped = 0
	for i, url in enumerate(urls, start=1):
		try:
			tracks = dl.get_download_queue(url)
			skipped += dl.unavailable
			if dump_info is not None:
				_write_diagnostics(dl, tracks, dump_info)
			if not tracks:
				raise ValueError("No available tracks")
			if not encode_mp3 or any(dl.is_soundcloud(track) for track in tracks):
				dl.require_ffprobe()
		except Exception as exc:
			failures.append(f"URL {i}")
			logger.error("Failed URL %s/%s (%s)", i, len(urls), exc, exc_info=print_exceptions)
			continue
		for j, track in enumerate(tracks, start=1):
			title = track.get("title") or track.get("id") or "Unknown track"
			logger.info('Processing "%s" (%s/%s, URL %s/%s)', title, j, len(tracks), i, len(urls))
			try:
				if _process_track(dl, track, options):
					saved += 1
				else:
					skipped += 1
			except Exception as exc:
				failures.append(f"URL {i}, track {j} ({track.get('id') or title})")
				logger.error('Failed "%s" (%s)', title, exc, exc_info=print_exceptions)
	summary = f"{saved} saved, {skipped} skipped, {len(failures)} failed"
	if failures:
		raise click.ClickException(f"{summary}. Retry: {'; '.join(failures)}")
	logger.info("Done. %s", summary)


def _write_diagnostics(dl: Dl, tracks: list, folder: Path):
	"""Include only derived values. Extractor responses may contain private URLs."""
	folder.mkdir(parents=True, exist_ok=True)
	rows = [
		{
			"service": "soundcloud" if dl.is_soundcloud(track) else "youtube",
			"artwork": bool(track.get("thumbnail") or track.get("thumbnails")),
			"album": bool(track.get("album")),
			"format": dl.get_output_extension(dl.is_soundcloud(track)),
		}
		for track in tracks
	]
	with tempfile.NamedTemporaryFile("w", dir=folder, prefix="shiradl-", suffix=".json", delete=False, encoding="utf-8") as file:
		json.dump({"tracks": rows, "unavailable": dl.unavailable}, file, indent=2)
	logger.info("Saved queue diagnostics to %s", file.name)


@dataclass(frozen=True)
class TrackOptions:
	temp_root: Path
	preview: bool
	overwrite: bool
	single_folder: bool
	save_cover: bool
	cover_img: Path | None
	cover_crop: str
	id3v23: bool
	preserve_title: bool


def _metadata(dl: Dl, track: dict, sc: bool, options: TrackOptions):
	"""Resolve details without losing the original set position on flat entries."""
	watch = dl.get_ytmusic_watch_playlist(track["id"], sc)
	tags = dl.get_tags(watch, track) if watch else None
	info = track.copy()
	if tags:
		single = tags["tracktotal"] == 1
	else:
		link = track.get("webpage_url") or track.get("original_url") or track.get("url")
		if link and (track.get("_type") in ("url", "url_transparent") or not track.get("webpage_url_domain")):
			full = dl.get_ydl_extract_info(link)
			info.update({k: v for k, v in full.items() if v is not None})
			for key in ("playlist", "playlist_index", "n_entries"):
				if key in track:
					info[key] = track[key]
		info["webpage_url_domain"] = "soundcloud.com" if sc else "youtube.com"
		tags = smart_metadata(info, dl.temp_path, fetch_cover=False, preserve_title=options.preserve_title)
		single = tags.get("comments") == TIGER_SINGLE
		if single or sc:
			tags["comments"] = info.get("webpage_url") or info.get("original_url") or link or ""
	extension = dl.get_output_extension(sc)
	tags = musicbrainz_enrich_tags(
		tags, extension == ".mp3", dl.exclude_tags, preserve_title=options.preserve_title,
	)
	if options.preserve_title and isinstance(info.get("title"), str) and info["title"].strip():
		tags["title"] = info["title"].strip()
	if sc and track.get("playlist"):
		tags["album"] = track["playlist"]
		single = False
	return tags, info, single, extension


def _process_track(dl: Dl, track: dict, options: TrackOptions) -> bool:
	sc = dl.is_soundcloud(track)
	source = ("soundcloud:" if sc else "youtube:") + str(track["id"])
	tags, info, single, extension = _metadata(dl, track, sc, options)
	tags[SOURCE_FIELD] = source
	base = dl.get_final_location(tags, extension, single, options.single_folder, track.get("_shiradl_playlist_name"))
	path = destination(base, source, dl.truncate or 255)
	skip = path.exists() and not options.overwrite
	cover_path = dl.get_cover_location(path)
	save_cover = options.save_cover and (options.overwrite or not cover_path.exists())
	cover = None
	if save_cover or (not skip and "cover" not in dl.exclude_tags):
		local = None
		if options.cover_img:
			key = (info.get("webpage_url") or info.get("original_url") or info.get("url")) if sc else None
			local = get_cover_local(options.cover_img, key or str(track["id"]), sc)
		cover = prepare_cover(tags, info, local, dl.cover_format, options.cover_crop, dl.cover_size, dl.cover_quality)
	tags["cover_bytes"] = cover
	if skip:
		logger.info('Already saved, skipping "%s"', path)
	else:
		options.temp_root.mkdir(parents=True, exist_ok=True)
		with tempfile.TemporaryDirectory(dir=options.temp_root, prefix="shiradl-") as workspace:
			dl.temp_path = Path(workspace)
			try:
				# No user-provided filename or extractor ID goes into the scratch path.
				temp = dl.get_temp_location("track", sc)
				fixed = dl.get_fixed_location("track", sc)
				if options.preview:
					dl.stub_download(temp, sc)
				elif sc:
					dl.download_soundcloud(info.get("webpage_url") or info.get("original_url") or info["url"], temp)
				else:
					dl.download(track["id"], temp)
				dl.fixup(temp, fixed, sc)
				metadata_applier(tags, fixed, dl.exclude_tags, id3v23=options.id3v23)
				publish(fixed, path, replace=options.overwrite and path.exists(), source=source)
			finally:
				dl.temp_path = options.temp_root
		logger.info('Saved to "%s"', path)
	if save_cover and cover:
		try:
			publish(cover, cover_path, replace=options.overwrite)
		except OSError as exc:
			logger.warning("Could not save separate cover (%s)", exc)
	return not skip
