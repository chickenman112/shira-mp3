"""Offline metadata and artwork checks. All encoded audio is synthetic silence."""
import shutil
import subprocess
from io import BytesIO
from unittest.mock import Mock

import pytest
from mediafile import MediaFile
from PIL import Image

from shiradl import metadata, tagging


def _image(size=(100, 100), mode="RGB", color="white"):
	buffer = BytesIO()
	Image.new(mode, size, color).save(buffer, format="PNG")
	return buffer.getvalue()


def _cover(local, info=None, method="crop", size=1200, fmt="jpg"):
	return tagging.prepare_cover({}, info or {}, local, fmt, method, size, 94)


@pytest.fixture(autouse=True)
def no_remote_images(monkeypatch):
	monkeypatch.setattr(tagging.req, "get", Mock(side_effect=AssertionError("Unexpected HTTP request")))


@pytest.mark.parametrize("value, expected", [
	({"release_date": "20240229"}, ("2024", "2024-02-29T00:00:00Z")),
	({"release_date": "invalid", "upload_date": "2020-10-12"}, ("2020", "2020-10-12T00:00:00Z")),
	({"release_date": "2004-02"}, ("2004", None)),
	({"release_year": 2024}, ("2024", None)),
	({"upload_date": "20250229"}, (None, None)),
	({}, (None, None)),
])
def test_date_precision(value, expected):
	assert metadata.get_year(value) == expected


def test_optional_title_and_date(tmp_path):
	info = {"title": "Only title", "fulltitle": None, "playlist": "Collected works"}
	tags = metadata.smart_metadata(info, tmp_path)
	assert tags["title"] == "Only title"
	assert tags["album"] == "Collected works"
	assert "year" not in tags and "date" not in tags
	assert not tags.get("cover_bytes")
	assert metadata.smart_metadata({"title": None, "fulltitle": "Backup"}, tmp_path)["title"] == "Backup"
	assert metadata.smart_metadata({"release_year": "2001"}, tmp_path)["year"] == "2001"


def test_soundcloud_credit_and_disc_numbers(tmp_path):
	info = {
		"_shiradl_source": "soundcloud", "title": "Song", "uploader": "Label",
		"album": "Original release", "playlist": "Set", "disc_number": "2", "disc_total": 3,
	}
	tags = metadata.smart_metadata({**info, "artist": "Performer"}, tmp_path)
	assert tags["artist"] == tags["albumartist"] == "Performer"
	assert tags["album"] == "Set"
	assert (tags["disc"], tags["disctotal"]) == (2, 3)
	assert metadata.smart_metadata(info, tmp_path)["artist"] == "Label"


@pytest.mark.parametrize("raw,artist,title", [
	("Artist - Song (X Remix)", "Artist", "Song (X Remix)"),
	("Song (X Remix) - Artist", "Artist", "Song (X Remix)"),
	("Song - X Remix", "Artist", "Song - X Remix"),
	("Artist - Song [Live] [Official Audio]", "Artist", "Song [Live]"),
	("Song [Remastered]", "Artist", "Song [Remastered]"),
	("Song [2024 Version]", "Artist", "Song [2024 Version]"),
	("🐟", "Artist", "🐟"),
])
def test_title_variants_and_original_option(tmp_path, raw, artist, title):
	info = {"title": raw, "channel": artist}
	tags = metadata.smart_metadata(info, tmp_path)
	assert (tags["artist"], tags["title"]) == (artist, title)
	assert metadata.smart_metadata(info, tmp_path, preserve_title=True)["title"] == raw


def test_thumbnail_is_optional_and_never_fetched_during_tag_write(tmp_path, monkeypatch):
	info = {"title": "Song", "thumbnail": "https://example.invalid/a.jpg", "thumbnails": None}
	tags = metadata.smart_metadata(info, tmp_path, fetch_cover=False)
	assert tags["cover_url"] == info["thumbnail"]
	handle = Mock()
	monkeypatch.setattr(tagging, "MediaFile", lambda *a, **kw: handle)
	tagging.metadata_applier(tags, tmp_path / "fake.mp3", [])
	assert "images" not in vars(handle)
	assert _cover(None) is None


def test_local_cover_beats_network_and_supports_share_url(tmp_path):
	image = _image((128, 128), "RGBA")
	(tmp_path / "my track.png").write_bytes(image)
	url = "https://soundcloud.com/artist/my%20track/?si=example"
	local = tagging.get_cover_local(tmp_path, url, True)
	assert local == image
	processed = _cover(local, {"thumbnail": "https://example.invalid/pic"}, size=64)
	with Image.open(BytesIO(processed)) as saved:
		assert saved.format == "JPEG"
		assert saved.size == (64, 64)


def test_recover_from_bad_remote_images(monkeypatch):
	remote = Mock(side_effect=[
		TimeoutError(), Mock(status_code=500, content=_image(color="black")),
		Mock(status_code=200, content=b"<html>bad image</html>"),
		Mock(status_code=200, content=_image(color="white")),
	])
	monkeypatch.setattr(tagging.req, "get", remote)
	base = "https://example.invalid/"
	info = {
		"thumbnail": base + "failed",
		"thumbnails": [{"url": base + "good"}, {"url": base + "html"}, {"url": base + "failed"}],
	}
	with Image.open(BytesIO(_cover(None, info))) as image:
		assert image.getpixel((0, 0)) == (255, 255, 255)
	assert [call.args[0] for call in remote.call_args_list] == [
		base + "failed", base + "failed", base + "html", base + "good",
	]
	assert all(call.kwargs["timeout"] == (3, 5) for call in remote.call_args_list)


def test_unavailable_covers_have_bounded_attempts(monkeypatch):
	get = Mock(side_effect=TimeoutError("offline"))
	monkeypatch.setattr(tagging.req, "get", get)
	info = {"thumbnails": [{"url": f"https://example.invalid/{i}"} for i in range(30)]}
	assert _cover(None, info) is None
	assert get.call_count == 8


@pytest.mark.parametrize("shape, method", [
	((40, 30), "auto"), ((1, 3), "auto"), ((400, 301), "crop"), ((300, 400), "crop"),
])
def test_square_crop_preserves_edges(shape, method):
	with Image.open(BytesIO(_cover(_image(shape), method=method))) as image:
		assert image.size == (min(shape), min(shape))
		assert image.getpixel((0, 0)) == (255, 255, 255)


@pytest.mark.parametrize("shape", [(100, 100), (201, 110)])
def test_transparency_conversion_and_png_alpha(shape):
	data = _image(shape, "RGBA", (0, 0, 0, 0))
	with Image.open(BytesIO(_cover(data))) as image:
		assert image.format == "JPEG" and image.mode == "RGB"
		assert image.getpixel((0, 0)) == (255, 255, 255)
	with Image.open(BytesIO(_cover(data, fmt="png", method="pad"))) as image:
		assert image.format == "PNG" and image.mode == "RGBA"
		assert image.getpixel((50, 50))[-1] == 0


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires FFmpeg for silent fixture")
@pytest.mark.parametrize("suffix,codec,v23", [(".mp3", "libmp3lame", True), (".mp3", "libmp3lame", False), (".m4a", "aac", False)])
def test_written_tags_round_trip(tmp_path, suffix, codec, v23):
	path = tmp_path / ("silence" + suffix)
	subprocess.run([
		"ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
		"-t", "0.1", "-c:a", codec, str(path),
	], check=True)
	cover = _cover(_image((88, 125)))
	tags = {
		"title": "Silent fixture", "disc": 2, "disctotal": 3, "year": "1995", "date": "1995",
		"cover_bytes": cover, "mb_artistid": ["one", "two"], "mb_albumartistid": ["three", "four"],
		"mb_trackid": "recording", "mb_releasetrackid": "release-track",
	}
	tagging.metadata_applier(tags, path, [], id3v23=v23)
	saved = MediaFile(path)
	assert (saved.disc, saved.disctotal) == (2, 3)
	assert saved.year == 1995 and saved.month is None and saved.day is None
	assert saved.images[0].data == cover
	assert saved.mb_artistids == ["one", "two"]
	assert saved.mb_albumartistids == ["three", "four"]
	assert (saved.mb_trackid, saved.mb_releasetrackid) == ("recording", "release-track")
	if suffix == ".mp3":
		assert path.read_bytes()[:4] == (b"ID3\x03" if v23 else b"ID3\x04")
	tagging.metadata_applier(tags, path, ["disc", "disctotal", "cover"], id3v23=v23)
	saved = MediaFile(path)
	assert not saved.disc and not saved.disctotal and not saved.images
	tagging.metadata_applier({"date": "2004-02-29T00:00:00Z"}, path, [], id3v23=v23)
	saved = MediaFile(path)
	assert (saved.year, saved.month, saved.day) == (2004, 2, 29)
	assert (saved.disc, saved.disctotal) == (1, 1)
