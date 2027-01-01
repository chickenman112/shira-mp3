"""Add MusicBrainz IDs without clearing existing library metadata."""

import json
import os

import click
from mediafile import FileTypeError, MediaFile

from .musicbrainz import MBSong
from .util import end_path

SONG_EXTS = {"mp3", "aac", "m4a", "alac", "ogg", "opus", "flac", "ape", "wv", "mpc", "asf", "aiff", "dsf", "wav"}
MBID_TAG_KEYS = ("mb_trackid", "mb_releasetrackid", "mb_releasegroupid", "mb_artistid", "mb_albumartistid")
MULTI_IDS = {"mb_artistid", "mb_albumartistid"}


def is_supported_song_file(filename):
	if os.path.splitext(filename)[1][1:].lower() in SONG_EXTS:
		return True
	try:
		MediaFile(filename)
		return True
	except FileTypeError:
		return False


def process_directory(directory_or_file, fetch_complete, fetch_partial, dry_run, debug):
	failed = 0
	if os.path.isfile(directory_or_file):
		return int(process_song(str(directory_or_file), 0, 1, fetch_complete, fetch_partial, dry_run, debug) is False)
	for root, _, files in os.walk(directory_or_file):
		for i, name in enumerate(files):
			filepath = os.path.join(root, name)
			try:
				if is_supported_song_file(filepath):
					if process_song(filepath, i, len(files), fetch_complete, fetch_partial, dry_run, debug) is False:
						failed += 1
			except Exception as error:
				click.echo(f"Error processing {filepath} ({error})", err=True)
				failed += 1
	return failed


def _id_values(fields):
	"""Use one representation for comparing singular and multi-credit fields."""
	ids = {}
	for key in MBID_TAG_KEYS:
		value = fields.get(key + "s") if key in MULTI_IDS else None
		value = value or fields.get(key)
		if key in MULTI_IDS:
			if isinstance(value, str):
				value = [value]
			if isinstance(value, list) and value and all(isinstance(item, str) and item.strip() for item in value):
				ids[key] = value
		elif isinstance(value, str) and value.strip():
			ids[key] = value
	return ids


def has_all_mbid_tags(handle: MediaFile):
	return no_of_mbid_tags(handle) == len(MBID_TAG_KEYS)


def no_of_mbid_tags(handle: MediaFile):
	return len(_id_values(handle.as_dict()))


def process_song(filepath: str, ind: int, total: int, fetch_complete: bool, fetch_partial: bool, dry_run=False, debug=False):
	handle = MediaFile(filepath)
	current = _id_values(handle.as_dict())
	label = f"[{ind + 1}/{total}] {end_path(filepath, 2)}"
	if current and not fetch_complete and (not fetch_partial or len(current) == len(MBID_TAG_KEYS)):
		click.echo(f"{label} [skipped] Existing IDs")
		return
	if not handle.title or not handle.artist:
		click.echo(f"{label} [skipped] Missing title or artist")
		return

	try:
		mb = MBSong(
			title=handle.title, artist=handle.artist, album=handle.album or "",
			track_number=getattr(handle, "track", None), disc_number=getattr(handle, "disc", None),
			skip_clean_title=True, debug=debug,
		)
		mb.fetch_song()
		found = _id_values(mb.get_mbid_tags())
	except Exception as error:
		click.echo(f"{label} [skipped] MusicBrainz lookup failed ({type(error).__name__})", err=True)
		return False

	if not found:
		click.echo(f"{label} [skipped] No matching IDs")
		return

	# An incomplete lookup cannot safely replace existing IDs or mix two recordings.
	conflict = any(found[key] != current[key] for key in found.keys() & current.keys())
	if conflict and not (fetch_complete and current.keys() <= found.keys() and "mb_trackid" in found):
		click.echo(f"{label} [skipped] Conflicting IDs in partial match")
		return
	changes = {key: value for key, value in found.items() if current.get(key) != value}
	if not changes:
		click.echo(f"{label} [skipped] No changes")
		return
	if debug:
		click.echo(f"{label} Matched fields {', '.join(found)}", err=True)
	if dry_run:
		click.echo(f"{label} [dry-run] Proposed changes")
		click.echo(json.dumps(changes, indent=2))
		return
	for key, value in changes.items():
		setattr(handle, key + "s" if key in MULTI_IDS else key, value)
	if handle.type == "mp3" and handle.mgfile.tags.version[:2] == (2, 3):
		# Preserve the tag version of portable-player files when adding IDs.
		handle.id3v23 = True
	handle.save()
	click.echo(f"{label} [ok] Wrote {', '.join(changes)}")


@click.command()
@click.argument("input_path", type=click.Path(exists=True, file_okay=True, resolve_path=True))
@click.option("--fetch-complete", "-c", is_flag=True, help="Recheck all files, including files with complete MusicBrainz IDs.")
@click.option("--fetch-partial", "-p", is_flag=True, help="Fill missing IDs in partially tagged songs.")
@click.option("--dry-run", "-d", is_flag=True, help="Preview IDs without updating media files.")
@click.option("--debug", "-g", is_flag=True, help="Print lookup diagnostics to stderr. Does not imply --dry-run.")
def mbtag_cli(input_path: click.Path, fetch_complete=False, fetch_partial=False, dry_run=False, debug=False):
	"""Look up MusicBrainz IDs for an existing song or directory."""
	if process_directory(input_path, fetch_complete, fetch_partial, dry_run, debug):
		raise click.exceptions.Exit(1)


if __name__ == "__main__":
	mbtag_cli()
