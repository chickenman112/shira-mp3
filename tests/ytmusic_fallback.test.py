from pathlib import Path

from shiradl.dl import Dl


def make_downloader(tmp_path):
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
	)


def test_broken_ytmusic_response_uses_metadata_fallback(tmp_path):
	class BrokenYTMusic:
		def get_watch_playlist(self, video_id):
			raise KeyError("endpoint")

	dl = make_downloader(tmp_path)
	dl.ytmusic = BrokenYTMusic()

	assert dl.get_ytmusic_watch_playlist("video-id") is None


def test_track_without_ytmusic_album_uses_metadata_fallback(tmp_path):
	class AlbumlessYTMusic:
		def get_watch_playlist(self, video_id):
			return {"tracks": [{"length": "3:00", "album": None}]}

	dl = make_downloader(tmp_path)
	dl.ytmusic = AlbumlessYTMusic()

	assert dl.get_ytmusic_watch_playlist("video-id") is None
