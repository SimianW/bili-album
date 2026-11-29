"""Packet-aligned lossless cutting on small generated files (needs ffmpeg, no network)."""

import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from bili_album import packetcut
from bili_album.media import audio_info
from bili_album.packetcut import PacketCutError, audio_stream, cut_tracks, timeline

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
RATE = 48000
PACKET = 1024 / RATE


def gen(path: Path, codec: list[str]) -> Path:
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency=440:duration=10:sample_rate={RATE}", "-ac", "2", *codec, str(path)],
                   check=True)
    return path


@pytest.fixture(scope="module")
def aac(tmp_path_factory) -> Path:
    return gen(tmp_path_factory.mktemp("pc") / "src.m4a", ["-c:a", "aac", "-b:a", "128k"])


def hashes(path: Path) -> list[str]:
    return timeline(path, audio_stream(path))[1]


def test_contiguous_tracks_share_no_packet_and_drop_none(aac, tmp_path):
    ranges = [(0.0, 3.3), (3.3, 6.71), (6.71, 10.0)]
    dsts = [tmp_path / f"{i}.m4a" for i in range(3)]
    cuts = cut_tracks(aac, ranges, dsts)
    assert [c.mode for c in cuts] == ["packets"] * 3
    # Boundaries move forward to the next packet start, never back, by less than one packet.
    for (s, _), c in zip(ranges, cuts):
        assert s <= c.start + 1e-9 < s + PACKET
    assert cuts[0].end == cuts[1].start and cuts[1].end == cuts[2].start
    # Every source packet lands in exactly one file, in order.
    assert sum((hashes(d) for d in dsts), []) == hashes(aac)
    for c, d in zip(cuts, dsts):
        info = audio_info(d)
        assert info["codec"] == "aac" and info["start_time"] >= 0
        assert info["duration"] == pytest.approx(c.end - c.start, abs=0.002)



def test_length_ends_where_the_last_packet_ends(aac):
    # The AAC encoder pads the last frame; the MP4 trims it with the last packet's duration, but
    # ffmpeg (6.1 to 8.1) still decodes the whole frame. The length is the container's: 10 s.
    assert timeline(aac, audio_stream(aac))[0] == 10 * RATE



def test_edit_list_ending_past_the_last_frame_is_kept(aac, tmp_path):
    # Real downloads give the edit list whole milliseconds, ending a few samples past the last
    # frame; ffmpeg 6.1 / 7.0 then stretch the last packet's duration to it (8.1 does not).
    data = bytearray(aac.read_bytes())
    at = data.find(b"elst") + 12             # the first entry's duration, in movie ticks (ms)
    data[at:at + 4] = (10006).to_bytes(4, "big")
    src = tmp_path / "src.m4a"
    src.write_bytes(bytes(data))
    length = timeline(src, audio_stream(src))[0]
    assert 10 * RATE <= length <= 10006 * RATE // 1000
    [c] = cut_tracks(src, [(8.0, 10.0)], [tmp_path / "x.m4a"])
    assert c.end * RATE == pytest.approx(length)



def retime(src: Path, dst: Path, shift: str) -> Path:
    """Copy ``src`` with every packet's timestamps moved by ``shift`` samples (N = packet number)."""
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(src), "-c:a", "copy", "-bsf:a",
                    f"setts=pts=PTS+{shift}:dts=DTS+{shift}", str(dst)], check=True)
    return dst


def test_irregular_timestamps_of_dash_downloads_are_cut(aac, tmp_path):
    # Like real downloads: stts entries of 1008 and 1088 for 1024-sample frames, so the pts wander
    # up to 48 samples from the decoded count. Cuts are placed and verified on the pts timeline.
    src = retime(aac, tmp_path / "src.m4a", "-16*mod(N\\,5)")
    dsts = [tmp_path / f"{i}.m4a" for i in range(3)]
    cuts = cut_tracks(src, [(0.0, 3.3), (3.3, 6.71), (6.71, 10.0)], dsts)
    assert [c.mode for c in cuts] == ["packets"] * 3
    assert sum((hashes(d) for d in dsts), []) == hashes(src)



def test_a_steady_drift_past_half_a_frame_in_total_is_cut(aac, tmp_path):
    # A long download with a 1023 every 62 frames drifts 45 samples a minute: each frame is close to
    # where the last one ended, though the total passes 512. Here 2 a frame: 938 after 10 s.
    src = retime(aac, tmp_path / "src.m4a", "-2*N")
    [c] = cut_tracks(src, [(8.0, 10.0)], [tmp_path / "x.m4a"])
    assert c.mode == "packets"

def test_a_timestamp_jump_beyond_half_a_frame_is_rejected(aac, tmp_path):
    src = retime(aac, tmp_path / "src.m4a", "600*gte(N\\,200)")   # a 600-sample gap at packet 200
    with pytest.raises(PacketCutError, match="diverge"):
        timeline(src, audio_stream(src))

def test_verify_rejects_a_wrong_length(aac, tmp_path):
    d = tmp_path / "x.m4a"
    [c] = cut_tracks(aac, [(6.71, 10.0)], [d])
    stream, length = audio_stream(aac), Fraction(round((c.end - c.start) * RATE))
    packetcut._verify(d, stream, length, hashes(d))
    for wrong in (length - 256, length + 256):   # the 256-sample padding of the last AAC frame
        with pytest.raises(PacketCutError, match="length"):
            packetcut._verify(d, stream, wrong, hashes(d))

def test_gaps_are_left_out(aac, tmp_path):
    cuts = cut_tracks(aac, [(1.0, 2.0), (4.0, 5.0)], [tmp_path / "a.m4a", tmp_path / "b.m4a"])
    assert cuts[0].end < cuts[1].start
    assert audio_info(tmp_path / "a.m4a")["duration"] == pytest.approx(1.0, abs=PACKET + 0.002)


def test_refuses_bad_ranges_and_existing_files(aac, tmp_path):
    with pytest.raises(PacketCutError, match="overlap"):
        cut_tracks(aac, [(0.0, 5.0), (4.99, 8.0)], [tmp_path / "a.m4a", tmp_path / "b.m4a"])
    with pytest.raises(PacketCutError, match="does not fit"):
        cut_tracks(aac, [(9.0, 12.0)], [tmp_path / "c.m4a"])
    with pytest.raises(PacketCutError, match="no whole audio packet"):
        cut_tracks(aac, [(5.0, 5.005)], [tmp_path / "d.m4a"])
    d = tmp_path / "e.m4a"
    d.write_bytes(b"old")
    with pytest.raises(FileExistsError):
        cut_tracks(aac, [(0.0, 1.0)], [d])
    cut_tracks(aac, [(0.0, 1.0)], [d], overwrite=True)
    assert audio_info(d)["codec"] == "aac"
    assert not list(tmp_path.glob(".*part*")) and not list(tmp_path.glob(".packetcut-*"))


def test_failed_verification_leaves_no_file(aac, tmp_path, monkeypatch):
    def bad(*a, **k):
        raise PacketCutError("audio packets differ from the source range")
    monkeypatch.setattr(packetcut, "_verify", bad)
    d = tmp_path / "x.m4a"
    with pytest.raises(PacketCutError):
        cut_tracks(aac, [(0.0, 2.0)], [d])
    assert not d.exists() and not list(tmp_path.glob(".*part*"))


def test_other_codecs_are_encoded_as_alac(tmp_path):
    flac = gen(tmp_path / "src.flac", ["-c:a", "flac"])
    cuts = cut_tracks(flac, [(0.0, 4.0), (4.0, 10.0)], [tmp_path / "a.m4a", tmp_path / "b.m4a"])
    assert [c.mode for c in cuts] == ["encode", "encode"]
    assert audio_info(tmp_path / "a.m4a")["codec"] == "alac"


# ---------------------------------------------------------------- review regressions

def test_percent_in_the_folder_name(aac, tmp_path):
    for name in ("100% Love", "a%d b"):
        d = tmp_path / name
        cuts = cut_tracks(aac, [(0.0, 5.0), (5.0, 10.0)], [d / "1.m4a", d / "2.m4a"])
        assert [c.mode for c in cuts] == ["packets"] * 2 and (d / "2.m4a").exists()


def test_end_slightly_past_the_audio_is_the_end(aac, tmp_path):
    # apply.validate accepts an end up to 0.05 s past the source; the cut must accept it too.
    [c] = cut_tracks(aac, [(8.0, 10.03)], [tmp_path / "x.m4a"])
    assert c.end == pytest.approx(10.0, abs=PACKET)
    with pytest.raises(PacketCutError, match="does not fit"):
        cut_tracks(aac, [(8.0, 10.2)], [tmp_path / "y.m4a"])


def test_boundary_never_moves_before_the_planned_time():
    from fractions import Fraction
    from bili_album.packetcut import packet_ranges
    pos = [Fraction(1024 * i) for i in range(10)]
    # 1024.1 samples rounds to 1024, but the packet starting at 1024 lies before the plan.
    [(first, _)] = packet_ranges([(1024.1 / 44100, 9000 / 44100)], 44100, 10240, pos)
    assert first == 2


def test_overlap_within_a_millisecond_is_one_boundary():
    from fractions import Fraction
    from bili_album.packetcut import packet_ranges
    pos = [Fraction(480 * i) for i in range(200)]   # 10 ms packets at 48 kHz
    got = packet_ranges([(0.0, 1.0006), (1.0, 1.5)], 48000, 96000, pos)
    assert got[0][1] == got[1][0]


def test_failure_on_a_later_track_leaves_no_file_of_that_source(aac, tmp_path, monkeypatch):
    real, calls = packetcut._verify, []

    def second_fails(*a, **k):
        calls.append(1)
        if len(calls) == 2:
            raise PacketCutError("audio packets differ from the source range")
        return real(*a, **k)
    monkeypatch.setattr(packetcut, "_verify", second_fails)
    dsts = [tmp_path / "1.m4a", tmp_path / "2.m4a", tmp_path / "3.m4a"]
    with pytest.raises(PacketCutError):
        cut_tracks(aac, [(0.0, 3.0), (3.0, 6.0), (6.0, 9.0)], dsts)
    assert not any(d.exists() for d in dsts) and not list(tmp_path.glob(".*"))


def test_apply_removes_earlier_sources_and_reports_a_plan_error(aac, tmp_path, monkeypatch):
    import json
    from bili_album.apply import PlanError, apply_plan

    part2 = tmp_path / "p2.m4a"
    shutil.copy(aac, part2)
    tracks = [{"index": i, "start": 0.0, "end": 10.0, "title": t, "artist": "x", "album": "al",
               "album_artist": "x", "audio_path": str(src)} for i, t, src in ((1, "a", aac), (2, "b", part2))]
    plan = {"version": 1, "kind": "multipart", "tracks": tracks,
            "source": {"url": "", "title": "t", "audio_path": str(aac), "parts": 2},
            "album": {"title": "al", "artist": "x", "cover_path": ""}}
    p = tmp_path / "plan.json"
    p.write_text(json.dumps(plan, ensure_ascii=False))
    real = packetcut.cut_tracks

    def fail_second_source(src, *a, **k):
        if Path(src) == part2:
            raise PacketCutError("audio packets differ from the source range")
        return real(src, *a, **k)
    monkeypatch.setattr("bili_album.apply.cut_tracks", fail_second_source)
    with pytest.raises(PlanError, match="cut failed"):
        apply_plan(p, tmp_path / "out")
    assert not list((tmp_path / "out").rglob("*.m4a"))


def _apply_plan_file(tmp_path, sources_and_ranges, kind="multipart"):
    import json
    tracks = [{"index": i, "start": s, "end": e, "title": f"t{i}", "artist": "x", "album": "al",
               "album_artist": "x", "audio_path": str(src)}
              for i, (src, s, e) in enumerate(sources_and_ranges, 1)]
    plan = {"version": 1, "kind": kind, "tracks": tracks,
            "source": {"url": "", "title": "t", "audio_path": str(sources_and_ranges[0][0]),
                       "parts": len(tracks)},
            "album": {"title": "al", "artist": "x", "cover_path": ""}}
    p = tmp_path / "plan.json"
    p.write_text(json.dumps(plan))
    return p


def test_failed_force_run_keeps_the_old_files(aac, tmp_path, monkeypatch):
    from bili_album.apply import PlanError, apply_plan
    part2 = tmp_path / "p2.m4a"
    shutil.copy(aac, part2)
    p = _apply_plan_file(tmp_path, [(aac, 0.0, 10.0), (part2, 0.0, 10.0)])
    res = apply_plan(p, tmp_path / "out")
    before = [f.read_bytes() for f in res.files]
    real = packetcut.cut_tracks

    def fail_second_source(src, *a, **k):
        if Path(src) == part2:
            raise PacketCutError("audio packets differ from the source range")
        return real(src, *a, **k)
    monkeypatch.setattr("bili_album.apply.cut_tracks", fail_second_source)
    with pytest.raises(PlanError):
        apply_plan(p, tmp_path / "out", force=True)
    assert [f.read_bytes() for f in res.files] == before
    assert not list((tmp_path / "out").rglob(".*"))


def test_encode_path_failure_leaves_no_file(tmp_path, monkeypatch):
    flac = gen(tmp_path / "src.flac", ["-c:a", "flac"])
    real, calls = packetcut.cut, []

    def second_fails(*a, **k):
        calls.append(1)
        if len(calls) == 2:
            raise subprocess.CalledProcessError(1, "ffmpeg")
        return real(*a, **k)
    monkeypatch.setattr(packetcut, "cut", second_fails)
    dsts = [tmp_path / "a.m4a", tmp_path / "b.m4a"]
    with pytest.raises(PacketCutError):
        cut_tracks(flac, [(0.0, 4.0), (4.0, 10.0)], dsts)
    assert not any(d.exists() for d in dsts)


def test_encode_failure_after_the_part_file_is_written(tmp_path, monkeypatch):
    # ffmpeg dies after creating media.cut's hidden part file: no file is left, and apply reports a
    # cut failure (not an unexpected error).
    from bili_album import media
    from bili_album.apply import CutError, apply_plan
    from bili_album.messages import explain
    flac = gen(tmp_path / "src.flac", ["-c:a", "flac"])

    real = subprocess.run

    def dies(args, *a, **k):
        if args[0] != "ffmpeg":
            return real(args, *a, **k)
        Path(args[-1]).write_bytes(b"half")
        raise subprocess.CalledProcessError(1, args)
    monkeypatch.setattr(media.subprocess, "run", dies)
    p = _apply_plan_file(tmp_path, [(flac, 0.0, 4.0), (flac, 4.0, 10.0)], kind="compilation")
    with pytest.raises(CutError) as e:
        apply_plan(p, tmp_path / "out")
    assert explain(e.value, "cut").code == "cut_failed"
    assert not [x for x in (tmp_path / "out").rglob("*") if x.is_file()]


def test_cut_failures_and_range_problems_read_differently():
    from bili_album.apply import CutError, PlanError
    from bili_album.messages import explain
    assert explain(CutError(["cut failed: audio packets differ from the source range"]), "cut").code == "cut_failed"
    assert explain(PlanError(["range 9.000-12.000s does not fit the audio (10.000s)"]), "cut").code == "plan_problems"


def test_long_alac_packets_do_not_trip_the_duration_check(tmp_path):
    from bili_album.apply import apply_plan
    alac = tmp_path / "src.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=10:sample_rate=22050", "-ac", "2", "-c:a", "alac", str(alac)],
                   check=True)
    # 4096-sample packets are 186 ms at 22.05 kHz: each boundary can move by most of one.
    p = _apply_plan_file(tmp_path, [(alac, 0.0, 3.01), (alac, 3.01, 10.0)], kind="compilation")
    res = apply_plan(p, tmp_path / "out")
    assert [r["cut"] for r in res.rows] == ["packets", "packets"]
    assert not res.warnings, res.warnings


def test_float_rounding_does_not_turn_a_valid_overlap_into_an_error():
    from fractions import Fraction
    from bili_album.packetcut import packet_ranges
    pos = [Fraction(1024 * i) for i in range(100)]
    # 0.999 - 0.998 is a hair over 0.001 in floats; apply.validate accepts this overlap.
    got = packet_ranges([(0.0, 0.999), (0.998, 1.5)], 44100, 102400, pos)
    assert got[0][1] == got[1][0]


def test_long_titles_still_fit_while_staged(aac, tmp_path, monkeypatch):
    # Linux filesystems allow 255 bytes per name; the staged file (and packetcut's ".part" next to it)
    # must not be longer than the output name, whatever the title. (macOS counts characters, so the
    # limit itself does not reproduce here: check the names the cut is given.)
    import json
    from bili_album import apply as apply_mod
    title = "长" * 80
    p = _apply_plan_file(tmp_path, [(aac, 0.0, 5.0), (aac, 5.0, 10.0)], kind="compilation")
    plan = json.loads(p.read_text())
    plan["tracks"][0]["title"] = title
    p.write_text(json.dumps(plan, ensure_ascii=False))
    seen = []
    real = apply_mod.cut_tracks

    def spy(src, ranges, dsts, **k):
        seen.extend(dsts)
        return real(src, ranges, dsts, **k)
    monkeypatch.setattr(apply_mod, "cut_tracks", spy)
    res = apply_mod.apply_plan(p, tmp_path / "out")
    assert res.files[0].name == f"01-{title}.m4a" and res.files[0].exists()
    assert all(len(("." + d.stem + ".part.m4a").encode()) <= 64 for d in seen)


def test_tracks_of_one_part_listed_out_of_order_are_cut(aac, tmp_path):
    from bili_album.apply import apply_plan
    p = _apply_plan_file(tmp_path, [(aac, 5.0, 6.0), (aac, 1.0, 2.0)])
    res = apply_plan(p, tmp_path / "out")
    assert [round(r["cut_start"]) for r in res.rows] == [5, 1]


def test_encode_failure_keeps_an_existing_file_it_did_not_replace(tmp_path, monkeypatch):
    flac = gen(tmp_path / "src.flac", ["-c:a", "flac"])
    d = tmp_path / "a.m4a"
    d.write_bytes(b"old")
    real = subprocess.run

    def dies(args, *a, **k):
        if args[0] != "ffmpeg":
            return real(args, *a, **k)
        Path(args[-1]).write_bytes(b"half")
        raise subprocess.CalledProcessError(1, args)
    from bili_album import media
    monkeypatch.setattr(media.subprocess, "run", dies)
    with pytest.raises(PacketCutError):
        cut_tracks(flac, [(0.0, 4.0)], [d], overwrite=True)
    assert d.read_bytes() == b"old" and not list(tmp_path.glob(".*part*"))


def test_two_applies_into_one_folder_stage_apart(aac, tmp_path, monkeypatch):
    # Two singles written to the same OUTDIR must not share staging files.
    import json
    from bili_album import apply as apply_mod
    seen = []
    real = apply_mod.cut_tracks

    def spy(src, ranges, dsts, **k):
        seen.append([d.name for d in dsts])
        return real(src, ranges, dsts, **k)
    monkeypatch.setattr(apply_mod, "cut_tracks", spy)
    for n, title in enumerate(("a", "b")):
        (tmp_path / str(n)).mkdir()
        p = _apply_plan_file(tmp_path / str(n), [(aac, 0.0, 2.0)], kind="single")
        plan = json.loads(p.read_text())
        plan["tracks"][0]["title"] = title
        p.write_text(json.dumps(plan))
        apply_mod.apply_plan(p, tmp_path / "out")
    assert len(seen) == 2 and seen[0] != seen[1]
    assert sorted(f.name for f in (tmp_path / "out").iterdir()) == ["x - a.m4a", "x - b.m4a"]


def test_overlap_within_one_part_is_a_plan_problem(aac, tmp_path):
    import json
    from bili_album.apply import validate
    p = _apply_plan_file(tmp_path, [(aac, 0.0, 6.0), (aac, 5.0, 9.0)])
    assert any("overlap" in x for x in validate(json.loads(p.read_text())))


def test_file_that_appears_during_the_cut_is_not_overwritten(aac, tmp_path, monkeypatch):
    # The early "output exists" check passes, then another run writes the second file before the move.
    from bili_album.apply import PlanError, apply_plan
    p = _apply_plan_file(tmp_path, [(aac, 0.0, 5.0), (aac, 5.0, 10.0)], kind="compilation")
    real = packetcut.cut_tracks

    def cut_then_intrude(src, ranges, dsts, **k):
        done = real(src, ranges, dsts, **k)
        dsts[1].with_name("02-t2.m4a").write_bytes(b"other run")
        return done
    monkeypatch.setattr("bili_album.apply.cut_tracks", cut_then_intrude)
    with pytest.raises(PlanError, match="output exists"):
        apply_plan(p, tmp_path / "out")
    left = sorted(x.name for x in (tmp_path / "out").rglob("*") if x.is_file())
    assert left == ["02-t2.m4a"] and (tmp_path / "out/al/02-t2.m4a").read_bytes() == b"other run"


def test_place_without_hard_links_still_never_overwrites(tmp_path, monkeypatch):
    def no_links(*a):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(packetcut.os, "link", no_links)
    staged = [tmp_path / ".s0", tmp_path / ".s1"]
    for s in staged:
        s.write_bytes(b"new " + s.name.encode())
    (tmp_path / "b").write_bytes(b"other run")
    with pytest.raises(FileExistsError) as e:
        packetcut.place([(staged[0], tmp_path / "a"), (staged[1], tmp_path / "b")], overwrite=False)
    assert e.value.filename == str(tmp_path / "b")
    assert sorted(x.name for x in tmp_path.iterdir()) == ["b"] and (tmp_path / "b").read_bytes() == b"other run"
    staged[0].write_bytes(b"new")
    packetcut.place([(staged[0], tmp_path / "a")], overwrite=False)
    assert (tmp_path / "a").read_bytes() == b"new" and not staged[0].exists()


def test_a_boundary_exactly_on_a_packet_start_lands_on_that_packet():
    from fractions import Fraction
    from bili_album.packetcut import packet_ranges
    pos = [Fraction(1024 * i) for i in range(300)]
    # 3.2 s at 48 kHz is sample 153600, the start of packet 150; the float 3.2 lies just above it.
    got = packet_ranges([(0.0, 3.2), (3.2, 5.0)], 48000, 300 * 1024, pos)
    assert got[0][1] == got[1][0] == 150


def test_alac_from_a_caf_cuts_to_the_end(tmp_path):
    # The --audio path: its last packet has no duration (stts 0) though the frame holds 1228 samples.
    from bili_album.media import prepare_offline_audio
    caf = tmp_path / "src.caf"
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=3:sample_rate=44100", "-ac", "2", "-c:a", "alac", str(caf)],
                   check=True)
    src = prepare_offline_audio(caf, tmp_path / "src.m4a")
    dsts = [tmp_path / "a.m4a", tmp_path / "b.m4a"]
    cuts = cut_tracks(src, [(0.0, 1.0), (1.0, 3.0)], dsts)
    assert cuts[1].end == 3.0 and sum((hashes(d) for d in dsts), []) == hashes(src)
    assert audio_info(dsts[1])["duration"] == pytest.approx(cuts[1].end - cuts[1].start, abs=0.001)


def test_place_without_hard_links_removes_a_file_that_fails_to_close(tmp_path, monkeypatch):
    import errno
    import io

    class FailsAtClose(io.FileIO):
        def close(self):
            if not self.closed:
                super().close()
                raise OSError(errno.ENOSPC, "No space left on device")

    def no_links(*a):
        raise PermissionError(errno.EPERM, "Operation not permitted")
    monkeypatch.setattr(packetcut.os, "link", no_links)
    monkeypatch.setattr(packetcut, "open", lambda p, mode: FailsAtClose(p, mode[0]) if "x" in mode
                        else open(p, mode), raising=False)
    staged = tmp_path / ".s0"
    staged.write_bytes(b"new")
    with pytest.raises(OSError, match="No space"):
        packetcut.place([(staged, tmp_path / "a")], overwrite=False)
    assert not (tmp_path / "a").exists() and not staged.exists()
