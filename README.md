# shira-mp3

This is my fork of [shira](https://github.com/KraXen72/shira) for an old iPod. The command is still `shiradl`. Fresh installs save MP3 by default, and an existing `encode_mp3` setting takes precedence.

## Install on Windows

Install Python 3.11 or newer, [uv](https://docs.astral.sh/uv/) and FFmpeg with FFprobe and the libmp3lame encoder. From a checkout of this fork, run these commands in PowerShell.

```powershell
uv tool install --force --no-cache .
uv tool update-shell
```

Open a fresh terminal and run `shiradl --version`. You can also install the wheel from the [GitHub releases](https://github.com/chickenman112/shira-mp3/releases) with `uv tool install --force .\path-to-downloaded-wheel.whl`. The package on PyPI is maintained by the upstream project.

## Choose a format

Quote links in PowerShell so that any `&` stays inside the URL. Use media you have permission to download.

| Command | Result |
| --- | --- |
| `shiradl "URL"` | One track, a dedicated playlist or a SoundCloud set |
| `shiradl --ipod "URL"` | MP3, 192 kbps for transcoding, ID3v2.3 tags and a JPEG cover up to 600 × 600 |
| `shiradl --ipod --mp3-bitrate 256 "URL"` | The same preset with a higher transcode bitrate |
| `shiradl --no-encode-mp3 "URL"` | Keep YouTube audio in M4A for this run |
| `shiradl --playlist "URL"` | Expand the playlist attached to a YouTube watch link |
| `shiradl --preserve-title "URL"` | Keep the original source title, including bracketed text |
| `shiradl --url-txt .\links.txt` | Read one link per line, skipping blanks and lines beginning with `#` |

YouTube audio is transcoded to MP3 with FFmpeg at 320 kbps by default. `--mp3-bitrate` accepts 192, 256 or 320. SoundCloud links, including short share links, always produce MP3. An existing MP3 stream passes through without re-encoding, so the bitrate option only affects conversions.

Dedicated playlist URLs and SoundCloud sets keep their queue behavior. A watch link with both a video and a playlist selects one video unless you pass `--playlist`. Add `--use-playlist-name` to group files under the playlist name. If a set entry is unavailable, later tracks retain their original positions.

## Configuration

Your settings live in `%USERPROFILE%\.shiradl\config.json` on Windows. Command-line options take priority. Use `--config-location` to choose another JSON file or `--no-config-file` to ignore saved settings. A minimal iPod configuration looks like this.

```json
{
    "encode_mp3": true,
    "ipod": true,
    "mp3_bitrate": 192,
    "save_cover": false
}
```

- Use `--id3v23` or `--no-id3v23` to choose MP3 tag compatibility independently. The normal MP3 setting uses ID3v2.4.
- `--cover-img` accepts an image or a directory of images named with video IDs or SoundCloud track slugs. Local artwork takes priority. `--save-cover` writes a separate cover using the same prepared image as the embedded tag. Artwork failures are optional.
- `--exclude-tags "cover,lyrics,mb*"` skips those requests. MusicBrainz normally receives the title, artist and album for matching. See [mbtag](mbtag.md) for adding IDs to existing files.
- Use `--ffmpeg-location` to select an FFmpeg executable. The tool checks for FFprobe beside it and on PATH when a stream needs inspection.

## Files and previews

The default library is `./YouTube Music`. Each track gets its own working directory under `--temp-path`. Cleanup removes only that directory. The final file is staged on the destination drive before it becomes visible.

The embedded `SHIRADL_SOURCE` identifier distinguishes repeated requests from different tracks with the same filename. Unidentified or unrelated files keep their names and the new track gets a stable suffix. `--overwrite` replaces a matching track and, with `--save-cover`, its separate cover.

`--no-download` still requests metadata. It writes silent test files in a unique run directory beside the library, under `<library>.previews`. It cannot be combined with `--overwrite`. For a single-run preview, try `shiradl --no-download --ipod "URL"`.

A failed URL or track returns a nonzero exit code after the rest of the queue runs. The summary lists failed inputs for retry. Debug logging leaves existing files alone. To save diagnostics, pass `--dump-info .\diagnostics`. Each input produces a new JSON summary without URLs, titles, cookies or raw extractor responses.

## Tests

The offline suite generates silence and artwork locally. A loopback HTTP server exercises yt-dlp and FFmpeg without external media.

```powershell
uv sync --locked
uv run pytest -m "not download and not metadata and not smoke"
```

The separate `metadata`, `download` and `smoke` groups contact external services. Results depend on service availability, authentication and current metadata.
