"""Several artists in one field: splitting, the "/" join, multi-value tags, and the library folder."""

import shutil
import subprocess
from pathlib import Path

import pytest

from bili_album.artists import first_artist, join_artists, split_artists


@pytest.mark.parametrize("value, names", [
    ("周杰伦/费玉清", ["周杰伦", "费玉清"]),
    ("周杰伦 / 费玉清", ["周杰伦", "费玉清"]),
    ("周杰伦／费玉清", ["周杰伦", "费玉清"]),
    ("周杰伦、费玉清", ["周杰伦", "费玉清"]),
    ("周杰伦 & 费玉清", ["周杰伦", "费玉清"]),          # storefront join, every part CJK
    ("周杰伦，费玉清", ["周杰伦", "费玉清"]),
    ("a|b;c\\d", ["a", "b", "c", "d"]),                # Jellyfin's default delimiters
    ("Lady Gaga feat. Bruno Mars", ["Lady Gaga", "Bruno Mars"]),
    ("周杰伦 (feat. 杨瑞代)", ["周杰伦", "杨瑞代"]),
    ("Simon & Garfunkel", ["Simon & Garfunkel"]),      # "&" and "," inside Latin names stay
    ("Earth, Wind & Fire", ["Earth, Wind & Fire"]),
    ("周杰伦 & Lara", ["周杰伦 & Lara"]),
    ("AC/DC", ["AC/DC"]),                               # a name that holds a delimiter
    ("Soft Cell", ["Soft Cell"]),
    ("周杰伦/周杰伦", ["周杰伦"]),
    ("", []),
    # review round 1
    ("IU (아이유)", ["IU (아이유)"]),                    # brackets that belong to the name stay
    ("邓紫棋 (G.E.M.)", ["邓紫棋 (G.E.M.)"]),
    ("(G)I-DLE", ["(G)I-DLE"]),
    ("A＼B", ["A", "B"]),                               # full-width backslash
    ("K/DA", ["K/DA"]),
    ("AC/DC Tribute", ["AC/DC Tribute"]),
    ("A featuring B", ["A", "B"]),
    ("周杰伦 [feat. 杨瑞代]", ["周杰伦", "杨瑞代"]),
    # review round 2
    ("Jack/David", ["Jack", "David"]),                  # "k/Da" inside other names is not K/DA
    ("Frank/Daniel", ["Frank", "Daniel"]),
    ("ac/dc", ["ac/dc"]),                               # protected names keep their spelling
    ("周杰伦feat.杨瑞代", ["周杰伦", "杨瑞代"]),
    ("(周杰伦/费玉清)", ["周杰伦", "费玉清"]),
])
def test_split_artists(value, names):
    assert split_artists(value) == names


def test_known_catalog_names_stay_whole_only_as_whole_names():
    known = ["A/B", "A/B Project", "周杰伦"]
    assert split_artists("A/B Project/周杰伦", known) == ["A/B Project", "周杰伦"]       # longest first
    assert split_artists("周杰伦 feat. a/b project", known) == ["周杰伦", "a/b project"]
    assert split_artists("A/B Project", ["A/B"]) == ["A", "B Project"]                 # not a whole name there
    assert split_artists("XA/B", ["A/B"]) == ["XA", "B"]
    assert split_artists("周杰伦 & 费玉清", ["周杰伦", "费玉清"]) == ["周杰伦", "费玉清"]  # CJK "&" still splits
    assert split_artists("A/B Project/周杰伦") == ["A", "B Project", "周杰伦"]          # no catalog names


def test_join_and_first():
    assert join_artists(["周杰伦 & 费玉清", "费玉清", "林俊杰"]) == "周杰伦/费玉清/林俊杰"
    assert first_artist("周杰伦 & 费玉清") == "周杰伦" and first_artist("AC/DC") == "AC/DC"
    assert first_artist("") == ""


@pytest.mark.parametrize("title, artists", [
    # "/" in a title: the name next to the bracket first, then the joined set (see hints)
    ("周杰伦/费玉清《千里之外》", ["费玉清", "周杰伦/费玉清", "周杰伦"]),
    ("林俊杰 / 金莎《被风吹过的夏天》", ["金莎", "林俊杰/金莎", "林俊杰"]),
    ("周杰伦/费玉清/林俊杰/金莎/王力宏《歌曲》", ["王力宏", "周杰伦/费玉清/林俊杰/金莎/王力宏", "周杰伦", "费玉清",
                                       "林俊杰", "金莎"]),
    ("抖音/周杰伦《晴天》", ["周杰伦", "抖音/周杰伦", "抖音"]),      # an unknown label never comes first
    ("周杰伦 & 费玉清《千里之外》", ["周杰伦/费玉清", "周杰伦", "费玉清"]),
    ("【无损】周杰伦、费玉清 - 千里之外", ["周杰伦/费玉清", "周杰伦", "费玉清"]),
    ("HiRes无损 / 周杰伦《范特西》", ["周杰伦"]),
    ("Simon & Garfunkel《Bookends》", ["Simon & Garfunkel"]),
    ("国语/周杰伦《范特西》", ["周杰伦"]),                 # a label before "/" is not an artist
    ("华语经典/周杰伦《范特西》", ["周杰伦"]),
    ("Jay Chou/周杰伦《晴天》", ["周杰伦"]),               # an alias in another script: one artist
    ("民谣/赵雷《成都》", ["赵雷"]),                       # genre and role words are labels
    ("流行/周杰伦《范特西》", ["周杰伦"]),
])
def test_title_guess_keeps_every_artist(title, artists):
    from bili_album.hints import guess_from_title
    g = guess_from_title(title)
    assert g.artists == artists
    assert g.queries()[0].startswith(artists[0])


def test_split_names_are_not_spent_on_extra_searches():
    from bili_album.hints import guess_from_title
    g = guess_from_title("周杰伦/费玉清《千里之外》")
    assert "周杰伦" not in g.extra and "费玉清" not in g.extra


def test_netease_lists_are_joined_with_slash():
    from bili_album.catalog import NetEase
    al = NetEase._summary({"id": 1, "name": "x", "artists": [{"name": "周杰伦"}, {"name": "费玉清"}]})
    assert al.artist == "周杰伦/费玉清"


needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


@needs_ffmpeg
def test_tags_hold_one_value_per_artist(tmp_path):
    from mutagen.mp4 import MP4
    from bili_album.tag import read_tags, write_tags

    f = tmp_path / "t.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i", "sine=duration=1",
                    "-c:a", "aac", str(f)], check=True)
    write_tags(f, {"title": "千里之外", "artist": "周杰伦 & 费玉清", "album": "依然范特西",
                   "album_artist": "周杰伦", "track": 1})
    t = MP4(str(f)).tags
    assert t["\xa9ART"] == ["周杰伦", "费玉清"]
    assert [bytes(x).decode() for x in t["----:com.apple.iTunes:ARTISTS"]] == ["周杰伦", "费玉清"]
    assert t["aART"] == ["周杰伦"]
    got = read_tags(f)
    assert got["artist"] == "周杰伦/费玉清" and got["album_artist"] == "周杰伦"
    # Writing a single name again drops the second value and keeps the freeform tag in step.
    write_tags(f, {"title": "x", "artist": "周杰伦", "album": "y", "album_artist": "周杰伦", "track": 1})
    t = MP4(str(f)).tags
    assert t["\xa9ART"] == ["周杰伦"] and len(t["----:com.apple.iTunes:ARTISTS"]) == 1


@needs_ffmpeg
def test_older_files_with_one_joined_value_still_name_every_artist(tmp_path):
    """Files tagged before one-value-per-name (one "周杰伦 & 费玉清" aART, no ALBUMARTISTS) are split
    by the heuristics, so fix-library and the same-album check see two names; a file the tool
    writes now (freeform list present) keeps its stored names, "/" inside a name included."""
    from mutagen.mp4 import MP4
    from bili_album.tag import read_tags, write_tags

    f = tmp_path / "t.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i", "sine=duration=1",
                    "-c:a", "aac", str(f)], check=True)
    m = MP4(str(f))
    if m.tags is None:
        m.add_tags()
    m.tags["\xa9ART"], m.tags["aART"] = ["周杰伦 & 费玉清"], ["周杰伦 & 费玉清"]
    m.save()
    got = read_tags(f)
    assert got["album_artists"] == ["周杰伦", "费玉清"] and got["artists"] == ["周杰伦", "费玉清"]
    write_tags(f, {"title": "x", "artist": "A/B Project", "album": "y", "album_artist": "A/B Project",
                   "track": 1}, known=["A/B Project"])
    assert read_tags(f)["album_artists"] == ["A/B Project"]


def test_library_files_an_album_under_its_first_artist(tmp_path):
    from bili_album.config import Config
    from bili_album.library import destination
    cfg = Config(library_dir=tmp_path, jellyfin_library_path="/media/music")
    dest, cpath = destination(cfg, "周杰伦/费玉清", "千里之外")
    assert dest == tmp_path / "周杰伦" / "千里之外" and cpath == "/media/music/周杰伦/千里之外"
    assert destination(cfg, "AC/DC", "Back in Black")[0] == tmp_path / "AC_DC" / "Back in Black"


def test_single_file_name_lists_every_artist(tmp_path):
    from bili_album.apply import output_paths
    plan = {"kind": "single", "album": {"title": ""}, "tracks": [{"title": "千里之外", "artist": "周杰伦/费玉清"}]}
    _, [f] = output_paths(plan, tmp_path)
    assert f.name == "周杰伦、费玉清 - 千里之外.m4a"


def test_import_result_names_the_real_folder():
    from types import SimpleNamespace
    from bili_album.web.runner import map_result
    res = SimpleNamespace(status="imported", message="", error="",
                          import_result={"album_artist": "周杰伦/费玉清", "album": "千里之外",
                                         "dest": "/music/周杰伦/千里之外", "files": ["a"], "status": "imported"})
    assert map_result(res).result["folder"] == "周杰伦 / 千里之外"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_page_preview_uses_the_same_first_artist_rule():
    import json
    import re
    html = (Path(__file__).parents[1] / "src/bili_album/web/static/index.html").read_text(encoding="utf-8")
    fn = re.search(r"safeFolder\((\(s => \{.*?\|\| s; \}\))\(artist\)\)", html).group(1)
    cases = ["周杰伦/费玉清", "周杰伦 & 费玉清", "周杰伦、费玉清", "周杰伦，费玉清", "Simon & Garfunkel", "AC/DC",
             "AC/DC Tribute", "K/DA", "A featuring B", "Lady Gaga feat. Bruno Mars", "周杰伦 [feat. 杨瑞代]",
             "周杰伦【feat. 杨瑞代】", "A＼B", "a|b", "IU (아이유)", "周杰伦 & Lara", "周杰伦",
             "Jack/David", "ac/dc", "周杰伦feat.杨瑞代", "(周杰伦/费玉清)", "/周杰伦", "豈/周杰伦", "AC/DC/K/DA",
             "豈 & 周杰伦", "豈feat.周杰伦", "&周杰伦", "，周杰伦"]
    out = subprocess.run(["node", "-e", f"const f = {fn}; console.log(JSON.stringify({json.dumps(cases)}.map(f)))"],
                         capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [first_artist(c) for c in cases]
    # No lookbehind: Safari before 16.4 rejects it, and a syntax error would stop the whole page script.
    assert "(?<" not in html


class _NeteaseHttp:
    """Offline NetEase: every call answers with the same JSON."""
    def __init__(self, j):
        self.j = j

    def get_json(self, url, **kw):
        return self.j


_SONG = {"name": "X", "id": 70, "no": 1, "dt": 4000, "cd": "1", "ar": [{"name": "A/B Project"}, {"name": "周杰伦"}]}
_ALBUM_JSON = {"code": 200, "songs": [_SONG], "album": {"id": 7, "name": "合作曲", "size": 1,
                                                       "artists": [{"name": "A/B Project"}, {"name": "周杰伦"}]}}


def _netease_plan(tmp_path, album_json, kind="single", with_album=True):
    """Offline NetEase album -> Planner._assemble (one segment on its first track; ``with_album=False``:
    no catalog album, as when only tracks matched) -> plan, plus
    ``cut_and_file(plan, name)``: apply_plan, the written artist tags, and the dry-run import folder."""
    import json
    from types import SimpleNamespace
    from mutagen.mp4 import MP4
    from bili_album.apply import apply_plan
    from bili_album.catalog import CatAlbum, Catalog, NetEase
    from bili_album.config import Config
    from bili_album.hints import guess_from_title
    from bili_album.library import import_album
    from bili_album.plan import Planner, PlanOptions, Seg

    album = NetEase(_NeteaseHttp(album_json)).album(CatAlbum("netease", "7", album_json["album"]["name"], ""))
    audio = tmp_path / "v.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i", "sine=duration=4",
                    "-c:a", "aac", str(audio)], check=True)
    p = Planner(PlanOptions(workdir=tmp_path))
    p.catalog, p.guess, p.workdir = Catalog(None, []), guess_from_title(album.title), tmp_path
    p.rec = SimpleNamespace(exhausted=False)
    vi = SimpleNamespace(url="", bvid="", title=album.title, uploader="")
    ainfo = {"codec": "aac", "bitrate_kbps": 128, "sample_rate": 44100}
    segs = [Seg(0.0, 4.0, title=album.tracks[0].title, artist=album.tracks[0].artist, cat=album.tracks[0])]
    plan = p._assemble(vi, audio, ainfo, [], kind, segs, album if with_album else None, 4.0)
    cfg = Config(library_dir=tmp_path / "lib", jellyfin_library_path="/media/music")
    (tmp_path / "lib").mkdir()

    def cut_and_file(plan: dict, name: str) -> tuple[dict, str]:
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        [f] = apply_plan(path, tmp_path / name).files
        t = MP4(str(f)).tags
        free = {k: [bytes(x).decode() for x in t[f"----:com.apple.iTunes:{k}"]] for k in ("ARTISTS", "ALBUMARTISTS")}
        tags = {"©ART": t["\xa9ART"], "aART": t["aART"], **free}
        return tags, import_album(path, config=cfg, dry_run=True).dest
    return album, plan, cut_and_file


@needs_ffmpeg
def test_catalog_artist_names_stay_whole_in_tags_and_folder(tmp_path):
    album, plan, cut_and_file = _netease_plan(tmp_path, _ALBUM_JSON)
    assert album.artist == album.tracks[0].artist == "A/B Project/周杰伦"     # string comparisons unchanged
    assert list(album.artists) == list(album.tracks[0].artists) == ["A/B Project", "周杰伦"]
    tags, dest = cut_and_file(plan, "catalog")
    assert tags == {k: ["A/B Project", "周杰伦"] for k in ("©ART", "aART", "ARTISTS", "ALBUMARTISTS")}
    assert Path(dest).parent == tmp_path / "lib" / "A_B Project"
    # The same text typed by hand (no catalog names) is split by the usual rules.
    del plan["album"]["catalog_artists"]
    plan["tracks"][0].pop("catalog_artists", None)
    tags, dest = cut_and_file(plan, "typed")
    assert tags["©ART"] == ["A", "B Project", "周杰伦"] and Path(dest).parent.name == "A"


@needs_ffmpeg
def test_catalog_names_split_each_credit_with_its_own_names(tmp_path):
    """The album credits two artists A and B; the track credits one artist named "A/B". Each field
    is split with the names of its own credit, so the album is not filed under one "A/B"."""
    song = {"name": "X", "id": 70, "no": 1, "dt": 4000, "cd": "1", "ar": [{"name": "A/B"}]}
    album_json = {"code": 200, "songs": [song], "album": {"id": 7, "name": "合作曲", "size": 1,
                                                          "artists": [{"name": "A"}, {"name": "B"}]}}
    _, plan, cut_and_file = _netease_plan(tmp_path, album_json)
    tags, dest = cut_and_file(plan, "credits")
    assert tags["aART"] == tags["ALBUMARTISTS"] == ["A", "B"]
    assert tags["©ART"] == tags["ARTISTS"] == ["A/B"]
    assert Path(dest).parent == tmp_path / "lib" / "A"


@needs_ffmpeg
def test_compilation_without_catalog_album_keeps_its_track_credit_whole(tmp_path):
    """No catalog album, every track by one catalog artist "A/B Project": the album artist comes
    from the tracks, and so do the names it is split with."""
    song = {"name": "X", "id": 70, "no": 1, "dt": 4000, "cd": "1", "ar": [{"name": "A/B Project"}]}
    album_json = {"code": 200, "songs": [song], "album": {"id": 7, "name": "现场", "size": 1,
                                                          "artists": [{"name": "A/B Project"}]}}
    _, plan, cut_and_file = _netease_plan(tmp_path, album_json, kind="compilation", with_album=False)
    assert plan["album"]["artist"] == "A/B Project"
    tags, dest = cut_and_file(plan, "compilation")
    assert tags["aART"] == tags["ALBUMARTISTS"] == tags["©ART"] == ["A/B Project"]
    assert Path(dest).parent == tmp_path / "lib" / "A_B Project"
