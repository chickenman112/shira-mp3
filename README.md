# shira-mp3

I have no idea how most of this works.

This is basically normal `shiradl`, except I added a little escape hatch for old devices that want actual MP3 files instead of YouTube's usual AAC/M4A thing.

Important bit: just renaming `.m4a` to `.mp3` would be fake and bad. The file would still be AAC in disguise. This version adds `--encode-mp3`, which makes ffmpeg actually re-encode the downloaded audio with `libmp3lame`, so the final file is a real MP3.

## Install this local version

From this folder:

```powershell
uv tool install --force --no-cache .
```

That replaces the regular installed `shiradl` command with this local modified one. `--no-cache` matters when updating the fork because it stops `uv` from quietly reinstalling an older build with the same version number. You do not need to delete your config.

Do not run this unless you want the normal published version again:

```powershell
uv tool install shiradl
```

## Use it once

```powershell
shiradl --encode-mp3 "https://music.youtube.com/watch?v=whatever"
```

## Turn it on in the normal config

Your existing config should still live in the normal place, probably:

```text
C:\Users\maste\.shiradl\config.json
```

Add this:

```json
"encode_mp3": true
```

Then you can just use `shiradl` normally and it should spit out real `.mp3` files.

## SoundCloud works too now

Just paste a SoundCloud track exactly like you would paste a YouTube link:

```powershell
shiradl "https://soundcloud.com/artist/song"
```

Keep the quotes around copied share links. PowerShell treats the `&` bits in those links as commands when the URL is not quoted, so shiradl never gets a chance to read it.

The short share links work as well:

```powershell
shiradl "https://on.soundcloud.com/some-share-code"
```

Sets work too:

```powershell
shiradl "https://soundcloud.com/artist/sets/some-set"
```

It grabs each song in the set separately, keeps the set name as the album, numbers the tracks, grabs the art/date/uploader, adds the original SoundCloud link to the tags, and runs everything through the same folder and filename templates as YouTube.

SoundCloud output is always a real `.mp3`. It tries to use SoundCloud's MP3 stream directly so it does not pointlessly re-encode it. If SoundCloud only hands over another audio format, ffmpeg converts that one to MP3 as a fallback. You do not need `encode_mp3` turned on for SoundCloud links.

Weird titles are kept too, including titles made entirely out of emoji. Older PowerShell windows may print an emoji as something like `\U0001f41f`, but the actual filename and embedded title still contain the real character.

## What changed

- YouTube downloads still start from the normal AAC/M4A stream, because that is what YouTube gives us.
- If `encode_mp3` is on, ffmpeg does a final re-encode to MP3.
- SoundCloud tracks and sets now go through the whole metadata, tagging, and folder-sorting setup instead of the old half-connected code path.
- Tags still go through the existing `mediafile` tagging setup, and there are tests to make sure MP3 output is actually MP3 and still keeps tags.

This is mainly for my very old iPod, because apparently it has opinions.
