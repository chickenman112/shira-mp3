"""Offline tests for queueing, album tags, local paths and codec selection."""

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from shiradl.dl import Dl


@pytest.fixture
def make_dl(tmp_path, monkeypatch):
	monkeypatch.setattr("shiradl.dl.YTMusic", lambda: Mock())

	def factory(**options):
		return Dl(
			tmp_path / "library", tmp_path / "scratch", None, Path("ffmpeg"),
			"140", 1200, "jpg", 94, "{albumartist}/{album}", "{track:02d} {title}",
			options.pop("exclude_tags", None), options.pop("truncate", 60), **options,
		)

	return factory


@pytest.mark.parametrize("url,expand,single", [
	("https://www.youtube.com/watch?v=item&list=set", False, True),
	("https://music.youtube.com/watch?list=album&v=item", True, False),
	("https://youtu.be/item?list=album", False, True),
	("https://www.youtube.com/playlist?list=album", False, False),
	("https://music.youtube.com/watch?list=album", False, False),
	("https://soundcloud.com/demo/sets/example", False, False),
])
def test_ambiguous_watch_link_defaults_to_one_track(make_dl, url, expand, single):
	dl = make_dl(playlist=expand)
	with patch("shiradl.dl.YoutubeDL") as ydl:
		extract = ydl.return_value.__enter__.return_value.extract_info
		extract.return_value = {"id": "item"}
		dl.get_download_queue(url)
		extract.assert_called_once_with(url, download=False)
		assert ydl.call_args.args[0]["noplaylist"] is single


@pytest.mark.parametrize("source,expected", [
	("https://www.youtube.com/watch?v=item&ref=soundcloud.com", False),
	("https://notsoundcloud.com/track", False),
	("https://soundcloud.com.example.org/track", False),
	("https://soundcloud.com@example.org/track", False),
	("https://on.soundcloud.com/code", True),
	({"webpage_url_domain": "M.SOUNDCLOUD.COM"}, True),
	({"extractor": "soundcloud:set"}, True),
	({"extractor_key": "SoundcloudSet"}, True),
	({"extractor_key": "OtherSoundcloud"}, False),
	({"extractor": "youtube", "url": "https://soundcloud.com/file"}, False),
])
def test_source_uses_host_or_extractor_identity(source, expected):
	assert Dl.is_soundcloud(source) is expected


def test_redirects_and_unavailable_entries_preserve_positions(make_dl, tmp_path, monkeypatch, caplog):
	monkeypatch.chdir(tmp_path)
	sentinel = tmp_path / "info.json"
	sentinel.write_text("keep")
	dl = make_dl(dump_json=True)
	dl.get_ydl_extract_info = Mock(side_effect=[
		{"_type": "url", "id": "wrapper", "url": "https://soundcloud.com/artist/sets/demo"},
		{"title": "Set", "entries": [{"id": "one"}, None, {"id": "three", "playlist_index": 3}]},
	])
	queue = dl.get_download_queue("https://on.soundcloud.com/code")
	assert [(t["playlist_index"], t["n_entries"]) for t in queue] == [(1, 3), (3, 3)]
	assert all(t["album"] == "Set" for t in queue)
	assert "unavailable playlist entry 2" in caplog.text
	assert sentinel.read_text() == "keep"


def test_sparse_playlist_has_one_consistent_total(make_dl):
	dl = make_dl()
	dl.get_ydl_extract_info = Mock(return_value={"entries": [
		{"id": "first", "n_entries": 2}, {"id": "last", "playlist_index": "5"},
	]})
	queue = dl.get_download_queue("playlist")
	assert [(t["playlist_index"], t["n_entries"]) for t in queue] == [(1, 5), (5, 5)]


def test_redirect_loop_fails_cleanly(make_dl):
	dl = make_dl()
	dl.get_ydl_extract_info = Mock(return_value={"_type": "url", "url": "loop"})
	with pytest.raises(ValueError, match="redirected"):
		dl.get_download_queue("loop")


def _watch(index):
	return {
		"tracks": [{
			"videoId": str(index), "length": "2:00", "title": f"Track {index}",
			"album": {"id": "demo"}, "artists": [{"name": f"Artist {index}"}],
		}],
		"lyrics": f"words-{index}",
	}


def _set_album(dl):
	dl.ytmusic.get_album.return_value = {
		"title": "Demo Album", "artists": [{"name": "All Artists"}],
		"audioPlaylistId": "list", "trackCount": 10, "year": "2025", "disc_total": 3,
	}
	dl.get_ydl_extract_info = Mock(return_value={"entries": [{"id": str(n)} for n in range(1, 11)]})
	dl.ytmusic.get_lyrics.side_effect = lambda ref: {"lyrics": ref}


def test_ten_tracks_share_album_and_listing_but_never_track_tags(make_dl):
	dl = make_dl()
	_set_album(dl)
	tags = [dl.get_tags(_watch(i), {"disc_number": 2}) for i in range(1, 11)]
	dl.ytmusic.get_album.assert_called_once_with("demo")
	dl.get_ydl_extract_info.assert_called_once_with("https://www.youtube.com/playlist?list=list")
	assert dl.ytmusic.get_lyrics.call_count == 10
	for i, tag in enumerate(tags, 1):
		assert tag["track"] == i and tag["tracktotal"] == 10
		assert tag["title"] == f"Track {i}"
		assert tag["artist"] == f"Artist {i}"
		assert tag["lyrics"] == f"words-{i}"
		assert (tag["disc"], tag["disctotal"]) == (2, 3)
	another = make_dl()
	_set_album(another)
	another.get_tags(_watch(1), {})
	another.ytmusic.get_album.assert_called_once()


@pytest.mark.parametrize("watch", [None, {}, {"tracks": []}, {"tracks": [None]},
	{"tracks": [{"album": {"id": "demo"}}]}, {"tracks": [{"length": "1:00", "album": None}]}])
def test_incomplete_watch_data_triggers_metadata_fallback(make_dl, watch):
	dl = make_dl()
	dl.ytmusic.get_watch_playlist.return_value = watch
	assert dl.get_ytmusic_watch_playlist("demo") is None


@pytest.mark.parametrize("album", [None, {}, {"title": "Album", "artists": []}, {"title": 42, "artists": [{"name": "A"}]}])
def test_incomplete_album_triggers_metadata_fallback(make_dl, album):
	dl = make_dl()
	dl.ytmusic.get_album.return_value = album
	assert dl.get_tags(_watch(1), {}) is None


@pytest.mark.parametrize("field,value", [("title", None), ("artists", [{}]), ("videoId", None)])
def test_incomplete_song_triggers_metadata_fallback(make_dl, field, value):
	dl = make_dl()
	_set_album(dl)
	watch = _watch(1)
	watch["tracks"][0][field] = value
	assert dl.get_tags(watch, {}) is None


def test_excluded_or_absent_lyrics_are_not_requested(make_dl):
	dl = make_dl(exclude_tags="cover, Lyrics")
	_set_album(dl)
	assert "lyrics" not in dl.get_tags(_watch(1), {})
	dl.exclude_tags = []
	assert "lyrics" not in dl.get_tags({**_watch(1), "lyrics": None}, {})
	dl.ytmusic.get_lyrics.assert_not_called()


def test_unavailable_lyrics_do_not_block_original_title(make_dl):
	dl = make_dl(preserve_title=True)
	_set_album(dl)
	dl.ytmusic.get_lyrics.side_effect = TimeoutError()
	watch = _watch(1)
	watch["tracks"][0]["title"] = "One_Track [Official Video]"
	tags = dl.get_tags(watch, {})
	assert tags["title"] == "One_Track [Official Video]"
	assert "lyrics" not in tags


@pytest.mark.parametrize("title", ["CON", "com1", "nuL.txt", "LPT²", "CONOUT$"])
def test_reserved_windows_device_names_are_safe(make_dl, title):
	dl = make_dl()
	path = dl.get_final_location({"title": title, "albumartist": "AUX"}, ".mp3", is_single=True)
	assert path.parent.name == "_AUX"
	assert path.name == f"_{title}.mp3"


@pytest.mark.parametrize("title,limit", [("x", 4), ("...", 5), ("A/B?C\x00D.", 60), ("🐟" * 100, 13)])
def test_filename_has_nonempty_stem_within_utf16_limit(make_dl, title, limit):
	dl = make_dl(truncate=limit)
	path = dl.get_final_location({"title": title, "albumartist": "Artist.  "}, ".mp3", is_single=True)
	assert path.suffix == ".mp3" and path.stem
	assert not path.parent.name.endswith((" ", "."))
	assert not set(path.stem).intersection('/?\x00')
	assert not path.stem.endswith((" ", "."))
	assert len(path.name.encode("utf-16-le")) <= max(5, limit) * 2


def test_temp_names_cannot_escape_working_folder(make_dl):
	dl = make_dl()
	for song_id in ("../demo", r"..\demo", "C:/abs", "NUL"):
		assert dl.get_temp_location(song_id).parent == dl.temp_path
		assert dl.get_fixed_location(song_id).parent == dl.temp_path


def test_ffprobe_resolves_next_to_configured_ffmpeg(make_dl, monkeypatch, tmp_path):
	dl = make_dl()
	suffix = ".exe" if os.name == "nt" else ""
	dl.ffmpeg_location = tmp_path / ("ffmpeg" + suffix)
	probe = tmp_path / ("ffprobe" + suffix)
	for tool in (dl.ffmpeg_location, probe):
		tool.touch()
		tool.chmod(0o755)
	monkeypatch.setenv("PATH", "")
	assert Path(dl.require_ffprobe()) == probe


def test_missing_ffprobe_has_clear_diagnostic(make_dl, monkeypatch):
	dl = make_dl()
	monkeypatch.setattr("shiradl.dl.shutil.which", lambda _: None)
	with pytest.raises(FileNotFoundError, match="FFprobe"):
		dl.require_ffprobe()


def test_keep_m4a_is_aac_passthrough(make_dl):
	dl = make_dl(encode_mp3=False)
	src = dl.get_temp_location("silent")
	dest = dl.get_fixed_location("silent")
	dl.stub_download(src)
	dl.fixup(src, dest)
	assert dest.suffix == ".m4a"
	assert dl.get_audio_codec(dest) == "aac"


@pytest.mark.parametrize("kbps", [192, 256, 320])
def test_youtube_mp3_transcode_skips_probe_and_uses_selected_bitrate(make_dl, kbps):
	dl = make_dl(encode_mp3=True, mp3_bitrate=kbps)
	dl.require_ffprobe = Mock(side_effect=AssertionError("unexpected probe"))
	src = dl.get_temp_location("silent")
	dest = dl.get_fixed_location("silent")
	dl.stub_download(src)
	dl.fixup(src, dest)
	info = subprocess.check_output([
		"ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
		"stream=codec_name,bit_rate", "-of", "json", str(dest),
	], text=True)
	stream = json.loads(info)["streams"][0]
	assert stream["codec_name"] == "mp3"
	assert int(stream["bit_rate"]) == kbps * 1000


@pytest.mark.parametrize("codec,expected", [("mp3", "copy"), ("opus", "libmp3lame")])
def test_soundcloud_native_mp3_passthrough_and_conversion(make_dl, codec, expected):
	dl = make_dl(encode_mp3=True, mp3_bitrate=192)
	dl.get_audio_codec = Mock(return_value=codec)
	with patch("shiradl.dl.subprocess.run") as run:
		dl.fixup(Path("audio"), Path("fixed.mp3"), is_soundcloud=True)
	command = run.call_args.args[0]
	assert expected in command
	assert ("192k" in command) == (codec != "mp3")
