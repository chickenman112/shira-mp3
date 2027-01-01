"""Synthetic MusicBrainz responses and silent audio. No service or account required."""

import subprocess
from unittest.mock import Mock

import pytest
from click.testing import CliRunner
from mediafile import MediaFile
from mutagen.id3 import ID3
from requests.exceptions import Timeout

from shiradl import mbtag
from shiradl import musicbrainz as mb


@pytest.fixture(autouse=True)
def session(monkeypatch):
	fake = Mock()
	fake.get.side_effect = AssertionError("Network is disabled for these tests")
	monkeypatch.setattr(mb, "CachedSession", lambda *args, **kwargs: fake)
	monkeypatch.setattr(mb.time, "sleep", Mock())
	return fake


def response(key, entries, status=200):
	result = Mock(status_code=status)
	result.json.return_value = {key: entries}
	return result


def credit(name):
	return {"artist": {"id": f"artist-{name}", "name": name}}


def release(name="Hits", *, number=2, artist="Various Artists", track_id="release-track"):
	item = {"id": track_id, "title": "Song", "number": str(number)}
	return {
		"title": name, "release-group": {"id": f"group-{name}"},
		"artist-credit": [credit(artist)], "media": [{"position": 1, "track": [item]}],
	}


def recording(*releases, title="Song", artist="A", rid="recording"):
	return {"id": rid, "title": title, "artist-credit": [credit(artist)], "releases": list(releases)}


@pytest.fixture
def song_path(tmp_path):
	path = tmp_path / "silence.mp3"
	subprocess.run([
		"ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
		"-t", "0.1", "-c:a", "libmp3lame", str(path),
	], check=True)
	handle = MediaFile(path)
	handle.title, handle.artist, handle.album = "Song", "A", "Hits"
	handle.track = 2
	handle.mb_artistid = "artist-A"
	handle.save()
	return path


@pytest.mark.parametrize("kind", ["timeout", "empty", "conflict", "malformed", "no-change"])
def test_unsuccessful_partial_refresh_does_not_touch_audio(song_path, session, kind):
	before = song_path.read_bytes()
	if kind == "timeout":
		session.get.side_effect = Timeout()
	elif kind == "malformed":
		session.get.side_effect = [response("unexpected", [])]
	else:
		artists = [] if kind == "empty" else [{"name": "A", "id": "wrong" if kind == "conflict" else "artist-A"}]
		session.get.side_effect = [response("recordings", []), response("artists", artists)]
	result = CliRunner().invoke(mbtag.mbtag_cli, [str(song_path), "--fetch-partial"])
	assert result.exit_code == int(kind in {"timeout", "malformed"}), result.output
	assert "[skipped]" in result.output and "[ok]" not in result.output
	assert song_path.read_bytes() == before


def test_debug_dry_run_keeps_user_files_and_prints_proposed_updates(song_path, tmp_path, session, monkeypatch):
	monkeypatch.chdir(tmp_path)
	info = tmp_path / "info.json"
	info.write_bytes(b"keep me")
	before = song_path.read_bytes()
	session.get.side_effect = [response("recordings", [recording(release())])]
	result = CliRunner().invoke(mbtag.mbtag_cli, [str(song_path), "-p", "--debug", "--dry-run"])
	assert result.exit_code == 0, result.output
	assert "mb_trackid" in result.output and "matching candidates" in result.stderr
	assert info.read_bytes() == b"keep me" and song_path.read_bytes() == before


def test_saved_mp3_separates_recording_and_release_track_ids(song_path, session):
	session.get.side_effect = [response("recordings", [recording(release())])]
	result = CliRunner().invoke(mbtag.mbtag_cli, [str(song_path), "-p"])
	assert result.exit_code == 0, result.output
	handle = MediaFile(song_path)
	assert handle.mb_artistid == "artist-A"
	assert handle.mb_albumartistid == "artist-Various Artists"
	assert handle.mb_releasegroupid == "group-Hits"
	raw = ID3(song_path)
	assert raw["UFID:http://musicbrainz.org"].data == b"recording"
	assert raw["TXXX:MusicBrainz Release Track Id"].text == ["release-track"]


@pytest.mark.parametrize("id3v23", [True, False])
def test_multiple_artist_ids_roundtrip(song_path, session, id3v23):
	handle = MediaFile(song_path, id3v23=id3v23)
	handle.artist = "A & B"
	handle.save()
	item = recording(release())
	item["artist-credit"].append(credit("B"))
	item["releases"][0]["artist-credit"] = [credit("C"), credit("D")]
	session.get.side_effect = [response("recordings", [item])]
	result = CliRunner().invoke(mbtag.mbtag_cli, [str(song_path), "--fetch-complete"])
	assert result.exit_code == 0, result.output
	handle = MediaFile(song_path)
	assert handle.mgfile.tags.version[:2] == (2, 3 if id3v23 else 4)
	assert handle.mb_artistids == ["artist-A", "artist-B"]
	assert handle.mb_albumartistids == ["artist-C", "artist-D"]


def test_no_mixed_candidates_or_stale_recording(session):
	song = mb.MBSong("Song", "A", "Hits")
	song.save_song_dict([recording(release())])
	rejected = [recording(release("Different"), title="Other"), recording(release(), artist="B")]
	session.get.side_effect = [response("recordings", rejected), response("artists", [{"name": "A", "id": "solo"}])]
	song.fetch_song()
	assert song.get_mb_tags() == {"artist": "A", "title": None, "album": None}
	assert {k: v for k, v in song.get_mbid_tags().items() if v} == {"mb_artistid": "solo"}


@pytest.mark.parametrize("reverse", [True, False])
def test_choose_exact_across_all_recordings_and_releases(reverse):
	song = mb.MBSong("Song", "A", "Hits")
	albums = [release("Hits Vol. 2"), release("Hits")]
	rows = [recording(release("Hits Vol. 3"), rid="other"), recording(*(albums[::-1] if reverse else albums))]
	song.save_song_dict(rows[::-1] if reverse else rows)
	assert song.mb_trackid == "recording"
	assert song.mb_releasegroupid == "group-Hits"


def test_track_position_breaks_tie_but_ambiguous_release_stays_unset():
	items = [recording(release(number=1, track_id="t1"), release(number=2, track_id="t2"))]
	song = mb.MBSong("Song", "A", "Hits", track_number=2)
	song.save_song_dict(items)
	assert song.mb_releasetrackid == "t2"
	song = mb.MBSong("Song", "A", "Hits")
	song.save_song_dict(items)
	assert song.mb_trackid == "recording"
	assert song.album_dict is None and song.mb_releasetrackid is None
	song.save_song_dict([recording(release()), recording(release(), rid="other")])
	assert not any(song.get_mbid_tags().values())


def test_no_release_track_id_without_specific_track():
	song = mb.MBSong("Song", "A", "Hits")
	album = release()
	album["media"] = [{"tracks": [{"id": "wrong", "recording": {"id": "other"}, "title": "Song"}]}]
	song.save_song_dict([recording(album)])
	assert song.mb_trackid == "recording"
	assert song.mb_releasetrackid is None
	assert song.mb_trackid != song.mb_releasetrackid


def test_artist_match_must_include_every_credit():
	credits = [credit("A"), credit("B"), credit("C")]
	credits[0]["joinphrase"] = ", "
	credits[1]["joinphrase"] = " & "
	assert mb.check_artist_match("A, B & C", credits)
	assert not mb.check_artist_match("A", credits)


@pytest.mark.parametrize("performer", ["A", "B"])
def test_compilations_keep_album_artist_and_preserve_title(session, performer):
	album = release()
	album["date"] = "1998"
	session.get.side_effect = [response("recordings", [recording(album, artist=performer)])]
	tags = {"title": "SONG", "album": "Hits", "artist": performer, "albumartist": performer}
	result = mb.musicbrainz_enrich_tags(tags, preserve_title=True)
	assert result["albumartist"] == "Various Artists"
	assert result["mb_albumartistid"] == "artist-Various Artists"
	assert result["mb_artistid"] == f"artist-{performer}"
	assert result["year"] == "1998" and "date" not in result
	assert result["title"] == "SONG"


def test_exclusion_bypasses_lookups_and_server_error_is_bounded(session):
	tags = {"title": "Song", "artist": "A", "album": "Hits"}
	before = tags.copy()
	assert mb.musicbrainz_enrich_tags(tags, exclude_tags=["mb*"]) == before
	session.get.assert_not_called()
	session.get.side_effect = [response("recordings", [], 503), response("recordings", [], 503)]
	assert mb.musicbrainz_enrich_tags(tags) == before
	assert session.get.call_count == 2
	assert all(call.kwargs["timeout"] == mb.REQUEST_TIMEOUT for call in session.get.call_args_list)


def test_retry_only_transient_failures(session):
	song = mb.MBSong("Song", "A", "Hits")
	session.get.side_effect = [Timeout(), response("recordings", [recording(release())])]
	song.fetch_song()
	assert song.mb_trackid == "recording"
	assert session.get.call_count == 2
	session.get.reset_mock()
	session.get.side_effect = [response("recordings", [], 400)]
	with pytest.raises(RuntimeError, match="400"):
		song.fetch_song()
	assert session.get.call_count == 1
	assert not any(song.get_mbid_tags().values())


@pytest.mark.parametrize("extension,codec", [("mp3", "libmp3lame"), ("m4a", "aac")])
def test_enrichment_writes_compatible_ids_to_new_files(session, tmp_path, extension, codec):
	from shiradl.tagging import metadata_applier

	path = tmp_path / f"silence.{extension}"
	subprocess.run([
		"ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
		"-t", "0.1", "-c:a", codec, str(path),
	], check=True)
	item = recording(release())
	item["artist-credit"].append(credit("B"))
	session.get.side_effect = [response("recordings", [item])]
	tags = {"title": "Song", "artist": "A & B", "album": "Hits", "track": 2}
	enriched = mb.musicbrainz_enrich_tags(tags, skip_encode=extension == "mp3")
	metadata_applier(enriched, path, ["cover"])
	handle = MediaFile(path)
	assert handle.mb_trackid == "recording"
	assert handle.mb_releasetrackid == "release-track"
	assert handle.mb_artistids == ["artist-A", "artist-B"]
	assert handle.mb_albumartistid == "artist-Various Artists"
