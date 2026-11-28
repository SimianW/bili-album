"""Where an album goes in the library, and whether the folder already there holds the same album.

An album is filed under its first album artist (``LIBRARY_DIR/<first>/<album>``), so two albums with
one title and one first artist but different co-artists (周杰伦/费玉清 and 周杰伦/Lara) map to the
same folder. :func:`path_conflict` tells them apart by album-artist names: the incoming album's
against the per-name ``aART`` / ``ALBUMARTISTS`` values of the ``.m4a`` files already there. Only the
same set of names (any case, any order) is the same album, which ``library.import_album`` reports as
``duplicate`` and may replace; anything else, a folder with no tagged file included, is a path
conflict that is never replaced.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

from .apply import sanitize
from .artists import split_artists
from .config import Config
from .tag import read_tags


def album_artist_names(tags: Iterable[dict], fallback: str = "") -> list[str]:
    """The album artists as stored in an album's ``read_tags`` dicts (the first file that names
    any), else its artists, else ``fallback`` split into names."""
    tags = list(tags)
    for key in ("album_artists", "artists"):
        names = next((t[key] for t in tags if t.get(key)), None)
        if names:
            return list(names)
    return split_artists(fallback)


def destination(cfg: Config, album_artist: str | list[str], album: str) -> tuple[Path, str]:
    """(host folder, the same folder as Jellyfin sees it) for an album. ``album_artist``: the names
    as stored, or one field to split (``artists.split_artists``); the first names the folder."""
    lib = cfg.library_dir
    if lib is None:
        from .library import JellyfinError   # library imports this module
        raise JellyfinError("BILI_ALBUM_LIBRARY_DIR is not configured")
    names = split_artists(album_artist) if isinstance(album_artist, str) else list(album_artist)
    rel = Path(sanitize(names[0] if names else "Unknown Artist")) / sanitize(album or "Unknown Album")
    return Path(lib) / rel, f"{cfg.jellyfin_library_path.rstrip('/')}/{rel.as_posix()}"


def folder_album_artists(folder: Path) -> list[str]:
    """The album artists of the first ``.m4a`` in ``folder`` that names any ([] if none does)."""
    for p in sorted(folder.iterdir()):
        if p.is_file() and p.suffix.lower() == ".m4a" and not p.name.startswith("."):
            try:
                names = read_tags(p)["album_artists"]
            except Exception:     # not a readable MP4: says nothing about who made the album
                continue
            if names:
                return names
    return []


def path_conflict(dest: Path, album_artists: list[str]) -> str:
    """Why the existing, non-empty folder ``dest`` must not be taken for an album by
    ``album_artists`` ("" when it holds the same album)."""
    have = folder_album_artists(dest)
    if have and {x.casefold() for x in have} == {x.casefold() for x in album_artists}:
        return ""
    there = f"album artists {have}" if have else "no file with an album artist"
    return (f"{dest} already holds another album ({there}; incoming album artists {album_artists}): "
            "not imported, nothing replaced")
