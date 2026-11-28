"""Several artists in one name field: how they are recognised, written and filed.

Jellyfin (through the ATL tag reader) turns a tag that holds several values into several
artists with no library setting. Splitting one value on delimiters only happens when the owner
turns on the library's custom tag delimiters (default ``/ | ; \\``). So the tool:

- writes ``"/"`` between names wherever it builds a combined name (catalogs, title guesses),
  ``ARTIST_SEP``, the first of Jellyfin's default delimiters;
- writes every name as its own value in ``©ART`` / ``aART`` and in the ``ARTISTS`` /
  ``ALBUMARTISTS`` freeform tags (:mod:`bili_album.tag`), and reads them back joined with ``"/"``;
- keeps whole the names a catalog listed one by one (the plan's ``album.catalog_artists``, from
  NetEase's artist arrays), so "A/B Project" from the catalog stays one artist;
- files an album under its first album artist (``LIBRARY_DIR/<first>/<album>``).

:func:`split_artists` recognises names joined with Jellyfin's delimiters (``/ | ; \\`` and their
full-width forms), ``、``, and ``feat.`` / ``ft.`` / ``featuring``. ``&`` and commas are part of many names
(Simon & Garfunkel, Earth, Wind & Fire), so they split only when every part is written in CJK
script, as in ``周杰伦 & 费玉清`` from a storefront. ``_NO_SPLIT`` matches whole names that contain a
delimiter themselves, and ``known`` (catalog names) does the same for the names it lists.
"""

from __future__ import annotations

import re

ARTIST_SEP = "/"
_DELIMS = re.compile(r"\s*[/／|｜;；\\＼、]\s*|(?:\s+|\s*[(（\[【]\s*)(?:feat\.?|ft\.?|featuring)\s+"
                     r"|(?<=[぀-ヿ㐀-鿿가-힯豈-﫿])\s*(?:feat|ft)\.\s*", re.I)
# A protected name only counts as a whole name: "Jack/David" holds "k/Da" but is two artists.
_NO_SPLIT = re.compile(r"(?<![A-Za-z0-9])(?:AC[/／]DC|K[/／]DA)(?![A-Za-z0-9])", re.I)
_CJK_JOIN = re.compile(r"\s*(?:&|＆|,|，)\s*")
_CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯豈-﫿]")
_LATIN = re.compile(r"[A-Za-z]")
# What may stand next to a whole name: the string's edge, a delimiter, a bracket or "feat." (split_artists).
_LEFT = re.compile(r"(?:^|[/／|｜;；\\＼、&＆,，(（\[【]|(?<![A-Za-z])(?:feat\.?|ft\.?|featuring))\s*$", re.I)
_RIGHT = re.compile(r"^\s*(?:$|[/／|｜;；\\＼、&＆,，)）\]】(（\[【]|(?:feat\.?|ft\.?|featuring)(?![A-Za-z]))",
                    re.I)


def cjk_name(s: str) -> bool:
    return bool(_CJK.search(s)) and not _LATIN.search(s)


_PAIRS = {"(": ")", "（": "）", "[": "]", "【": "】"}


def _drop_unmatched(p: str) -> str:
    """Remove only a bracket a feat. split left without its partner ("杨瑞代)" -> "杨瑞代");
    names like "IU (아이유)" or "(G)I-DLE" keep theirs."""
    for o, c in _PAIRS.items():
        if p.endswith(c) and p.count(c) > p.count(o):
            p = p[:-1].rstrip()
        if p.startswith(o) and p.count(o) > p.count(c):
            p = p[1:].lstrip()
    return p


def split_artists(value: str, known=()) -> list[str]:
    """The names in one artist field, in order, without repeats ("" -> []). ``known``: names a
    catalog listed one by one; each stays whole where it stands as a whole name (longest first)."""
    s = (value or "").strip()
    if not s:
        return []
    keep: dict[str, str] = {}

    def protect(m: re.Match) -> str:          # keeps the text as written ("ac/dc" stays "ac/dc")
        token = f"\x00{len(keep)}\x00"
        keep[token] = m.group(0)
        return token

    def restore(p: str) -> str:
        for token, name in keep.items():
            p = p.replace(token, name)
        return p
    for name in sorted({n.strip() for n in known if n and n.strip()}, key=len, reverse=True):
        s = re.sub(re.escape(name), lambda m: protect(m) if _LEFT.search(m.string[:m.start()])
                   and _RIGHT.match(m.string[m.end():]) else m.group(0), s, flags=re.I)
    s = _NO_SPLIT.sub(protect, s)
    out: list[str] = []
    for part in _DELIMS.split(s):
        pieces = _CJK_JOIN.split(part)
        if len(pieces) > 1 and not all(cjk_name(restore(p)) for p in pieces if p.strip()):
            pieces = [part]
        for p in pieces:
            whole = p.strip() in keep           # a protected name keeps its brackets too
            p = restore(p).strip()
            p = p if whole else _drop_unmatched(p)
            if p and p.casefold() not in {x.casefold() for x in out}:
                out.append(p)
    return out


def join_artists(names) -> str:
    """One field for several names: ``"A/B"``."""
    out: list[str] = []
    for n in names:
        for x in split_artists(n):
            if x.casefold() not in {y.casefold() for y in out}:
                out.append(x)
    return ARTIST_SEP.join(out)


def catalog_names(*items) -> list[str]:
    """The names catalogs listed one by one (``CatAlbum.artists`` / ``CatTrack.artists``) for
    ``items`` (None skipped), in order, without repeats: the plan's ``album.catalog_artists``."""
    return list(dict.fromkeys(n for it in items if it is not None for n in getattr(it, "artists", ()) or () if n))


def first_artist(value: str) -> str:
    """The first name of a field (the library folder for an album)."""
    names = split_artists(value)
    return names[0] if names else ""
