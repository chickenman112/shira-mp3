"""Exercise the CLI, FFmpeg and on-disk tags using only generated silence."""
import io
import json
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Barrier, Thread

import pytest
from click.testing import CliRunner
from mediafile import MediaFile
from mutagen.id3 import ID3
from PIL import Image

from shiradl.cli import TrackOptions, _process_track, cli
from shiradl.dl import Dl
from shiradl.output import destination, publish


def track(key="one", title="Demo", **extra):
    return {
        "id": key, "title": title, "artist": "Artist", "release_year": 2024,
        "webpage_url_domain": "youtube.com",
        "webpage_url": f"https://www.youtube.com/watch?v={key}", **extra,
    }


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Dl, "get_ydl_extract_info", lambda self, url: track(url))
    monkeypatch.setattr(Dl, "get_ytmusic_watch_playlist", lambda *a: None)
    monkeypatch.setattr(Dl, "download", lambda self, key, path: self.stub_download(path))
    config = tmp_path / "config.json"

    def invoke(*args, expect=0):
        result = CliRunner().invoke(cli, [
            "--config-location", str(config), "-e", "mb*", *args,
        ], catch_exceptions=False)
        assert result.exit_code == expect, result.output
        return result.output
    return invoke


def probe(path):
    raw = subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_name,bit_rate", "-of", "json", str(path),
    ])
    return json.loads(raw)["streams"][0]


def test_fresh_config_and_one_run_override(tmp_path, run):
    run("one")
    cfg = tmp_path / "config.json"
    defaults = json.loads(cfg.read_text())
    assert defaults["encode_mp3"] is True and defaults["mp3_bitrate"] is None
    assert "Sentinel" not in cfg.read_text()
    defaults["final_path"] = "custom"
    cfg.write_text(json.dumps(defaults))
    run("--no-encode-mp3", "two")
    run("two")
    for ext, codec in (("mp3", "mp3"), ("m4a", "aac")):
        path = tmp_path / "custom" / "Artist" / ("Demo." + ext)
        assert probe(path)["codec_name"] == codec
        assert MediaFile(path).shiradl_source == "youtube:two"
    assert json.loads(cfg.read_text()) == defaults
    run("--no-encode-mp3", "two")
    assert len(list(Path("custom").rglob("*.m4a"))) == 1


def test_old_saved_m4a_preference_is_respected(run):
    Path("config.json").write_text('{"encode_mp3": false}')
    run("one")
    assert list(Path("YouTube Music").rglob("*.m4a"))
    run("--encode-mp3", "one")
    assert list(Path("YouTube Music").rglob("*.mp3"))


def test_invalid_config_and_input_fail_cleanly(run):
    Path("config.json").write_text("{")
    assert "Cannot read" in run("one", expect=1)
    assert "FFmpeg not found" in run("-n", "--ffmpeg-location", "no-such-ffmpeg", "one", expect=1)
    assert "Cookies file" in run("-n", "-c", "not-a-file.txt", "one", expect=1)
    assert "No URL inputs" in run("-n", "-u", "no-input.txt", expect=1)
    assert "--truncate" in run("-n", "--truncate", "4", "one", expect=2)
    assert "incompatible" in run("-n", "--ipod", "--no-encode-mp3", "one", expect=2)


def test_ipod_and_cover_round_trip(run):
    Image.new("RGBA", (1200, 800), (85, 40, 52, 128)).save("local.png")
    run("--ipod", "--cover-img", "local.png", "--save-cover", "one")
    path = Path("YouTube Music/Artist/Demo.mp3")
    assert ID3(path).version[:2] == (2, 3)
    assert int(probe(path)["bit_rate"]) == 192000
    sidecar = (path.parent / "Cover.jpg").read_bytes()
    assert MediaFile(path).images[0].data == sidecar
    with Image.open(io.BytesIO(sidecar)) as cover:
        assert cover.format == "JPEG" and cover.size == (600, 600)
    run("--ipod", "--no-id3v23", "--mp3-bitrate", "256", "-o", "one")
    assert ID3(path).version[:2] == (2, 4)
    assert int(probe(path)["bit_rate"]) == 256000


def test_preview_cannot_replace_song_or_count_as_real(run):
    path = Path("YouTube Music/Artist/Demo.mp3")
    run("--no-download", "one")
    assert not path.exists()
    assert len(list(Path("YouTube Music.previews").rglob("*.mp3"))) == 1
    run("one")
    old = path.read_bytes()
    assert "cannot be combined" in run("--no-download", "--overwrite", "one", expect=2)
    run("--no-download", "one")
    assert path.read_bytes() == old
    assert len(list(Path("YouTube Music.previews").rglob("*.mp3"))) == 2


def test_cleanup_on_failure_skip_and_success_and_retry_summary(run, monkeypatch):
    root = Path("temp")
    root.mkdir()
    sentinel = root / "mine"
    sentinel.write_text("keep")
    Path("info.json").write_text("unrelated")
    run("one")
    run("one")

    def extract(self, url):
        if url == "bad":
            raise ValueError("no information")
        return track(url, url)

    def download(self, key, path):
        if key == "broken":
            path.write_bytes(b"incomplete")
            raise OSError("interrupted")
        self.stub_download(path)

    monkeypatch.setattr(Dl, "get_ydl_extract_info", extract)
    monkeypatch.setattr(Dl, "download", download)
    Path("batch.txt").write_text("# sample\nbad\n\nbroken\nok\n", encoding="utf-8-sig")
    output = run("-u", "--log-level", "DEBUG", "batch.txt", expect=1)
    assert "1 saved, 0 skipped, 2 failed" in output
    assert "URL 1" in output and "broken" in output
    assert Path("info.json").read_text() == "unrelated"
    assert sentinel.read_text() == "keep" and list(root.iterdir()) == [sentinel]


def test_concurrent_tracks_only_remove_owned_workspaces(tmp_path, monkeypatch):
    barrier = Barrier(2)
    root = tmp_path / "shared"
    root.mkdir()
    (root / "mine").write_text("keep")
    monkeypatch.setattr(Dl, "get_ytmusic_watch_playlist", lambda *args: None)

    def download(self, key, path):
        self.stub_download(path)
        barrier.wait(timeout=20)
        assert len(list(root.glob("shiradl-*"))) == 2
        barrier.wait(timeout=20)

    monkeypatch.setattr(Dl, "download", download)

    def save(key):
        dl = Dl(tmp_path / "music", root, None, Path("ffmpeg"), "140", 1200, "jpg", 94,
                "{albumartist}/{album}", "{track:02d} {title}", "cover,mb*", 60, encode_mp3=True)
        opts = TrackOptions(root, False, False, False, False, None, "auto", False, False)
        return _process_track(dl, track(key, key), opts)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert all(pool.map(save, ["one", "two"]))
    assert list(root.iterdir()) == [root / "mine"]
    assert len(list((tmp_path / "music").rglob("*.mp3"))) == 2


@pytest.mark.parametrize("limit", [5, 12, 60])
def test_collisions_and_repeated_runs(tmp_path, run, monkeypatch, limit):
    monkeypatch.setattr(Dl, "get_ydl_extract_info", lambda self, url: track(url, "A?B" if url == "one" else "A:B"))
    run("--truncate", str(limit), "one", "two")
    before = {f: f.stat().st_mtime_ns for f in tmp_path.rglob("*.mp3")}
    assert len(before) == 2
    assert all(len(f.name) <= limit for f in before)
    assert {MediaFile(f).shiradl_source for f in before} == {"youtube:one", "youtube:two"}
    run("--truncate", str(limit), "two", "one")
    assert before == {f: f.stat().st_mtime_ns for f in tmp_path.rglob("*.mp3")}


def test_unknown_file_never_overwritten_even_with_force(run):
    p = Path("YouTube Music/Artist/Demo.mp3")
    p.parent.mkdir(parents=True)
    p.write_bytes(b"mine")
    run("--overwrite", "one")
    assert p.read_bytes() == b"mine"
    assert len(list(p.parent.glob("*.mp3"))) == 2
    assert destination(p, "youtube:one", 60) != p


@pytest.mark.parametrize("interrupt", [False, True])
def test_interrupted_stage_preserves_complete_destination(monkeypatch, tmp_path, interrupt):
    target = tmp_path / "old.mp3"
    target.write_bytes(b"old")
    payload = tmp_path / "new.mp3"
    payload.write_bytes(b"complete audio")

    def partial_copy(src, dest):
        dest.write_bytes(b"partial")
        if interrupt:
            raise OSError("volume unavailable")

    monkeypatch.setattr(shutil, "copyfile", partial_copy)
    with pytest.raises(OSError):
        publish(payload, target, replace=True)
    assert target.read_bytes() == b"old"
    assert not list(tmp_path.glob("*.part"))


def test_no_clobber(tmp_path):
    path = tmp_path / "cover"
    publish(b"before", path, replace=False)
    with pytest.raises(FileExistsError):
        publish(b"after", path, replace=False)
    assert path.read_bytes() == b"before"
    publish(b"after", path, replace=True)
    assert path.read_bytes() == b"after"


def test_local_transport_soundcloud_set(run, tmp_path, monkeypatch, caplog):
    """Exercise real yt-dlp transfers on loopback for MP3 passthrough and AAC fallback."""
    for ext, encoder in [("mp3", "libmp3lame"), ("m4a", "aac")]:
        subprocess.run([
            "ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
            "-t", "1", "-c:a", encoder, "-b:a", "128k", str(tmp_path / ("source." + ext)),
        ], check=True)
    class AudioHandler(SimpleHTTPRequestHandler):
        extensions_map = {".m4a": "audio/mp4", ".mp3": "audio/mpeg"}

    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(AudioHandler, directory=str(tmp_path)))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"

        def extract(self, url):
            if url == "set":
                return {"title": "Set", "extractor": "soundcloud:set", "entries": [
                    {"id": "mp3", "url": base + "/source.mp3"}, None,
                    {"id": "m4a", "url": base + "/source.m4a"},
                ]}
            key = url.rsplit(".", 1)[1]
            return track(key, key, webpage_url=url, playlist_index=1, n_entries=1, album="Unrelated")

        monkeypatch.setattr(Dl, "get_ydl_extract_info", extract)
        monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
        run("--ipod", "set")
        assert "2 saved, 1 skipped, 0 failed" in caplog.text
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    files = sorted(Path("YouTube Music").rglob("*.mp3"))
    assert len(files) == 2
    for path, index, bitrate in zip(files, [1, 3], [128000, 192000]):
        song = MediaFile(path)
        assert (song.album, song.track, song.tracktotal) == ("Set", index, 3)
        assert song.shiradl_source == "soundcloud:" + song.title
        stream = probe(path)
        assert stream["codec_name"] == "mp3" and int(stream["bit_rate"]) == bitrate

def test_opt_in_diagnostics_use_unique_paths_and_omit_sensitive_values(run):
    Path("info.json").write_text("mine")
    run("--dump-info", "logs", "private-token")
    run("--dump-info", "logs", "private-token")
    assert Path("info.json").read_text() == "mine"
    files = list(Path("logs").glob("*.json"))
    assert len(files) == 2
    for report in files:
        assert "private-token" not in report.read_text()
        assert "youtube.com" not in report.read_text()
        assert json.loads(report.read_text())["tracks"][0]["service"] == "youtube"


def test_preserve_title_overrides_album_and_cleaning(run, monkeypatch):
    item = track("one", "Original [Official Audio]")
    monkeypatch.setattr(Dl, "get_ydl_extract_info", lambda self, url: item)
    monkeypatch.setattr(Dl, "get_ytmusic_watch_playlist", lambda *args: {"tracks": [{}]})
    monkeypatch.setattr(Dl, "get_tags", lambda *args: {
        "title": "Other", "tracktotal": 1, "track": 1, "artist": "Singer", "albumartist": "Singer", "album": "EP",
    })
    run("--preserve-title", "one")
    saved = next(Path("YouTube Music").rglob("*.mp3"))
    assert MediaFile(saved).title == item["title"]
