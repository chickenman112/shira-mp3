# mbtag

Use `mbtag` to look up MusicBrainz identifiers for an existing audio file or every supported file under a folder. Each lookup sends the artist, title and, when present, album name to MusicBrainz. The audio stays on your computer.

## Preview changes

```powershell
mbtag --dry-run "C:\Music\Album"
mbtag --dry-run --fetch-partial "C:\Music\Album\01 Song.mp3"
```

Check the proposed identifiers, then repeat the command without `--dry-run` to update the files. A dry run keeps audio files untouched. Add `--debug` to send HTTP status and match counts to stderr. Debugging does not create a response dump or enable preview mode.

## Which files change

- By default only files without MusicBrainz IDs are eligible. A title and artist are required.
- `--fetch-partial` (`-p`) also fills missing IDs on partially tagged files. Conflicting partial matches are skipped.
- `--fetch-complete` (`-c`) checks every file. It can replace conflicting IDs only when a matching recording and values for all previously populated ID fields are available.
- `--dry-run` (`-d`) prints the proposed changes without saving. `--debug` (`-g`) adds diagnostics.

Failed, empty and unchanged lookups never save the file. A failed lookup returns a nonzero command status after the rest of the folder is processed. A successful search with no matching IDs counts as a skip.

## MusicBrainz fields

| MediaFile field | Meaning |
| --- | --- |
| `mb_trackid` | Recording ID, stored in the MusicBrainz UFID frame on MP3 |
| `mb_releasetrackid` | ID of a specific track on a matched release, when the track can be identified |
| `mb_releasegroupid` | Release group of the selected edition |
| `mb_artistid` | Performer credit or credits for the recording |
| `mb_albumartistid` | Artist credit or credits for the album, which may differ from the performer |

An exact album match wins over a partial one. If several releases tie for the same recording, only the confirmed recording and performer IDs are available. Without an album name, the search also avoids assigning a release. An artist-only match never supplies an album artist or release ID.

See the [MusicBrainz Picard tag map](https://picard-docs.musicbrainz.org/en/v3.0/_static/MusicBrainz_Picard_Tag_Map.html) for the corresponding physical tags.
