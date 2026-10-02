from pathlib import Path

from shiradl import dl as dl_module
from shiradl import metadata
from shiradl.dl import Dl


def make_downloader(tmp_path, use_playlist_name = False):
	return Dl(
		Path("out"),
		tmp_path,
		None,
		Path("ffmpeg"),
		"140",
		1200,
		"jpg",
		94,
		"{albumartist}/{album}",
		"{track:02d} {title}",
		None,
		60,
		use_playlist_name=use_playlist_name,
	)


def test_soundcloud_set_expands_to_numbered_tracks(tmp_path):
	dl = make_downloader(tmp_path, use_playlist_name=True)
	dl.get_ydl_extract_info = lambda url: {
		"_type": "playlist",
		"id": "set-id",
		"title": "Test Set",
		"webpage_url": "https://soundcloud.com/example/sets/test-set",
		"webpage_url_domain": "soundcloud.com",
		"entries": [
			{"id": "one", "url": "https://soundcloud.com/example/one", "album": None},
			{"id": "two", "url": "https://soundcloud.com/example/two", "album": None},
		],
	}

	queue = dl.get_download_queue("https://soundcloud.com/example/sets/test-set")

	assert [track["id"] for track in queue] == ["one", "two"]
	assert [track["playlist_index"] for track in queue] == [1, 2]
	assert all(track["n_entries"] == 2 for track in queue)
	assert all(track["album"] == "Test Set" for track in queue)
	assert all(track["_shiradl_source"] == "soundcloud" for track in queue)
	assert all(track["_shiradl_playlist_name"] == "Test Set" for track in queue)


def test_soundcloud_detection_does_not_leak_into_youtube(tmp_path):
	dl = make_downloader(tmp_path)
	responses = {
		"soundcloud": {
			"id": "sc",
			"title": "SoundCloud Track",
			"webpage_url": "https://soundcloud.com/example/track",
			"webpage_url_domain": "soundcloud.com",
		},
		"youtube": {
			"id": "yt",
			"title": "YouTube Track",
			"webpage_url": "https://www.youtube.com/watch?v=yt",
			"webpage_url_domain": "youtube.com",
		},
	}
	dl.get_ydl_extract_info = lambda url: responses[url]

	soundcloud_track = dl.get_download_queue("soundcloud")[0]
	youtube_track = dl.get_download_queue("youtube")[0]

	assert dl.is_soundcloud(soundcloud_track)
	assert not dl.is_soundcloud(youtube_track)
	assert dl.get_output_extension(dl.is_soundcloud(soundcloud_track)) == ".mp3"
	assert dl.get_output_extension(dl.is_soundcloud(youtube_track)) == ".m4a"


def test_soundcloud_short_link_resolves_before_queueing(tmp_path):
	dl = make_downloader(tmp_path)
	short_url = "https://on.soundcloud.com/short-code"
	track_url = "https://soundcloud.com/example/track?si=share-id&utm_source=clipboard"
	responses = {
		short_url: {
			"_type": "url",
			"url": track_url,
			"webpage_url": short_url,
			"webpage_url_domain": "on.soundcloud.com",
			"extractor": "generic",
		},
		track_url: {
			"id": "track-id",
			"title": "Track Title",
			"webpage_url": "https://soundcloud.com/example/track",
			"webpage_url_domain": "soundcloud.com",
		},
	}
	dl.get_ydl_extract_info = lambda url: responses[url]

	queue = dl.get_download_queue(short_url)

	assert len(queue) == 1
	assert queue[0]["id"] == "track-id"
	assert queue[0]["title"] == "Track Title"
	assert queue[0]["_shiradl_source"] == "soundcloud"


def test_soundcloud_metadata_uses_set_and_track_numbers(tmp_path, monkeypatch):
	monkeypatch.setattr(metadata, "get_youtube_maxres_thumbnail", lambda info: info["thumbnail"])
	monkeypatch.setattr(metadata, "get_1x1_cover", lambda *args, **kwargs: b"cover")
	info = {
		"id": "track-id",
		"title": "Track Title",
		"fulltitle": "Track Title",
		"uploader": "Artist Name",
		"artist": None,
		"album": "Set Name",
		"playlist": "Set Name",
		"playlist_index": 3,
		"n_entries": 8,
		"upload_date": "20240102",
		"thumbnail": "https://example.com/cover.jpg",
		"webpage_url_domain": "soundcloud.com",
	}

	tags = metadata.smart_metadata(info, tmp_path)

	assert tags["title"] == "Track Title"
	assert tags["artist"] == "Artist Name"
	assert tags["albumartist"] == "Artist Name"
	assert tags["album"] == "Set Name"
	assert tags["track"] == 3
	assert tags["tracktotal"] == 8
	assert tags["year"] == "2024"


def test_soundcloud_emoji_only_title_is_not_cleaned_to_empty(tmp_path, monkeypatch):
	monkeypatch.setattr(metadata, "get_youtube_maxres_thumbnail", lambda info: info["thumbnail"])
	monkeypatch.setattr(metadata, "get_1x1_cover", lambda *args, **kwargs: b"cover")
	info = {
		"id": "emoji-track",
		"title": "\U0001f41f",
		"fulltitle": "\U0001f41f",
		"uploader": "Artist Name",
		"album": None,
		"upload_date": "20240102",
		"thumbnail": "https://example.com/cover.jpg",
		"webpage_url_domain": "soundcloud.com",
	}

	tags = metadata.smart_metadata(info, tmp_path)

	assert tags["title"] == "\U0001f41f"
	assert tags["album"] == "\U0001f41f (Single)"


def test_soundcloud_download_prefers_mp3_stream(tmp_path, monkeypatch):
	captured = {}

	class FakeYoutubeDL:
		def __init__(self, options):
			captured.update(options)

		def __enter__(self):
			return self

		def __exit__(self, *args):
			return None

		def download(self, url):
			captured["url"] = url

	monkeypatch.setattr(dl_module, "YoutubeDL", FakeYoutubeDL)
	dl = make_downloader(tmp_path)
	dl.download_soundcloud("https://soundcloud.com/example/track", tmp_path / "track.mp3")

	assert captured["format"] == "bestaudio[ext=mp3]/bestaudio"
	assert captured["url"] == "https://soundcloud.com/example/track"


def test_soundcloud_fixup_stays_real_mp3(tmp_path):
	dl = make_downloader(tmp_path)
	temp_location = dl.get_temp_location("track", is_soundcloud=True)
	fixed_location = dl.get_fixed_location("track", is_soundcloud=True)

	dl.stub_download(temp_location, is_soundcloud=True)
	dl.fixup(temp_location, fixed_location, is_soundcloud=True)

	assert fixed_location.suffix == ".mp3"
	assert dl.get_audio_codec(fixed_location) == "mp3"
