"""Publish finished files without confusing a name collision for a duplicate."""
import os
import shutil
import tempfile
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from mediafile import MediaField, MediaFile, MP3DescStorageStyle, MP4StorageStyle, UnreadableFileError


# A stable provider ID survives filename edits and doesn't depend on comment tags.
SOURCE_FIELD = "shiradl_source"
if not hasattr(MediaFile, SOURCE_FIELD):
    MediaFile.add_field(SOURCE_FIELD, MediaField(
        MP3DescStorageStyle("SHIRADL_SOURCE"),
        MP4StorageStyle("----:com.apple.iTunes:SHIRADL_SOURCE"),
    ))


def _same_track(path: Path, source: str) -> bool:
    if not path.is_file() or path.is_symlink():
        return False
    try:
        media = MediaFile(path)
        if media.shiradl_source:
            return media.shiradl_source == source
        # Recognize older YouTube files with an unambiguous video ID.
        url = urlsplit(media.comments or "")
        if url.hostname in {"youtube.com", "music.youtube.com", "www.youtube.com"}:
            video_id = parse_qs(url.query).get("v", [None])[0]
            return bool(video_id) and source == f"youtube:{video_id}"
    except (UnreadableFileError, OSError, ValueError):
        pass
    return False


def _name_variant(path: Path, source: str, limit: int, attempt: int) -> Path:
    # Reserve space in UTF-16 units (Windows), including for astral characters.
    room = max(1, limit - len(path.suffix))
    key = sha256(f"{source}/{attempt}".encode()).hexdigest()[:10]
    label = f" [{key}]" if room > 13 else key[:room]
    prefix = path.stem.encode("utf-16-le")[:2 * (room - len(label))].decode("utf-16-le", "ignore")
    return path.with_name(prefix.rstrip(" .") + label + path.suffix)


def destination(path: Path, source: str, limit: int) -> Path:
    """Reserve unknown existing names for their owners, even with --overwrite."""
    candidate = path
    for attempt in range(100):
        if not os.path.lexists(candidate) or _same_track(candidate, source):
            return candidate
        candidate = _name_variant(path, source, limit, attempt)
    raise FileExistsError(f"No free filename for {path}, increase --truncate")


def publish(payload: Path | bytes, path: Path, *, replace: bool, source: str | None = None):
    """Stage on the final volume. Fail without exposing incomplete files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    expected = len(payload) if isinstance(payload, bytes) else payload.stat().st_size
    if not expected:
        raise ValueError(f"Refusing to save an empty file to {path}")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".shiradl-", suffix=".part", delete=False) as tmp:
        stage = Path(tmp.name)
    try:
        if isinstance(payload, bytes):
            stage.write_bytes(payload)
        else:
            shutil.copyfile(payload, stage)
        if stage.stat().st_size != expected:
            raise OSError(f"Incomplete copy to {path}")
        if replace:
            if source and os.path.lexists(path) and not _same_track(path, source):
                raise FileExistsError(f"Another track now occupies {path}")
            os.replace(stage, path)
        elif os.name == "nt":
            os.rename(stage, path)  # On Windows this fails if another job got here first.
        else:
            os.link(stage, path)  # POSIX rename would clobber a concurrent writer.
    finally:
        stage.unlink(missing_ok=True)


def preview_folder(library: Path) -> Path:
    """Keep persistent, silent test results in their own sibling tree."""
    library = library.resolve()
    root = library.parent / (library.name + ".previews")
    root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="run-", dir=root))
