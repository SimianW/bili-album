"""Lossless cutting of several tracks from one source by whole audio packets, verified packet by packet.

``media.cut`` cuts each track on its own with ``-ss``/``-t`` and relies on an MP4 edit list to
hide the samples before the cut inside the first packet; two neighbouring files can then hold
the same packet. Here one source is split in a single ffmpeg ``segment`` pass at packet
boundaries, so consecutive files never share or drop a packet, and every exported file is
checked against the source: same codec, channels and sample rate, the planned length within
1 ms, and the SHA-256 of every packet equal to the source packets it came from.

A cut moves to the first packet that starts at or after the planned time (an AAC-LC packet is
1024 samples: 21-23 ms at 48 / 44.1 kHz; an ALAC packet 4096: about 93 ms at 44.1 kHz). An end
up to ``END_SLACK`` past the audio (the tolerance ``apply.validate`` allows) is the end of the
audio, and an overlap of at most ``OVERLAP`` (also allowed there) is a shared boundary. Sources that are not AAC or ALAC are left to
``media.cut``, which encodes them as ALAC. Entry point: :func:`cut_tracks`.
"""

from __future__ import annotations

import bisect
import errno
import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from .media import COPY_CODECS, cut


END_SLACK = 0.05   # seconds an end may run past the audio (apply.validate allows this much)
OVERLAP = 0.001    # seconds two ranges may overlap and still share one boundary (apply.validate)


class PacketCutError(ValueError):
    """The source or ffmpeg could not give a verified copy (not something a plan edit fixes)."""


class RangeError(PacketCutError):
    """A planned range does not fit the source's packets (overlap, past the end, too short)."""


@dataclass(frozen=True)
class Cut:
    """One exported file: where it really starts and ends on the source, and how it was made."""
    start: float
    end: float
    mode: str          # "packets" (stream copy at packet boundaries) or "encode" (media.cut)


def _ffprobe(path: Path, *options: str) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", *options, "-of", "json", str(path)],
                       capture_output=True, text=True, check=False)
    if r.returncode or r.stderr.strip():
        raise PacketCutError(f"ffprobe {path.name}: {r.stderr.strip() or 'probe failed'}")
    return json.loads(r.stdout)


def _ffmpeg(*args) -> None:
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-y", *map(str, args)],
                       capture_output=True, text=True, check=False)
    if r.returncode or r.stderr.strip():
        raise PacketCutError(f"ffmpeg: {r.stderr.strip() or 'export failed'}")


def audio_stream(path: Path) -> dict:
    """The first audio stream: index, codec_name, sample_rate, channels, time_base."""
    j = _ffprobe(path, "-select_streams", "a:0",
                 "-show_entries", "stream=index,codec_name,sample_rate,channels,time_base")
    streams = j.get("streams") or []
    if not streams or int(streams[0].get("sample_rate") or 0) <= 0:
        raise PacketCutError(f"{path.name}: no audio stream with a sample rate")
    return streams[0]


def timeline(path: Path, stream: dict) -> tuple[Fraction, list[str], list[Fraction]]:
    """(audio length in samples, packet hashes, packet start positions in samples from the first frame).

    The length is where the last packet ends on the container's timeline, not the decoded sample
    count: an AAC encoder pads the last 1024-sample frame and the MP4 trims that padding only
    through the last packet's duration (``stts`` / edit list end, e.g. 768); ffmpeg 6.1-8.1 decode
    the whole frame. Counting decoded samples made the last track's planned length too long by the
    padding (256 samples for 10 s at 48 kHz), while its file, which keeps that duration, was right."""
    j = _ffprobe(path, "-select_streams", str(stream["index"]), "-show_data_hash", "sha256",
                 "-show_entries", "frame=nb_samples,best_effort_timestamp:packet=pts,duration,data_hash")
    items = j.get("packets_and_frames") or []
    frames = [i for i in items if i.get("type") == "frame"]
    packets = [i for i in items if i.get("type") == "packet"]
    if not frames or not packets:
        raise PacketCutError(f"{path.name}: the audio stream has no packets to copy")
    origin = frames[0].get("best_effort_timestamp")
    if origin is None or any("pts" not in p or "data_hash" not in p for p in packets):
        raise PacketCutError(f"{path.name}: audio packets lack a usable copy timeline")
    per_tick = Fraction(stream["time_base"]) * int(stream["sample_rate"])
    # Cuts are placed and verified on this pts timeline, which the copied files carry. DASH
    # downloads have irregular stts entries ([(4,1024),(1,1016),...,(1,1072)] or a 1023 every 62
    # frames), so pts wander from the decoded sample count: -224 samples in the cache, and a steady
    # drift keeps growing with the length (45 samples a minute in one source). So each frame is
    # checked against where the previous one ended, within half a frame (512 for AAC-LC, 2048 for
    # ALAC; real downloads stay within 48): that catches a broken timeline (a jump or a gap) at
    # any length without failing long files that drift.
    expected, slack = Fraction(0), Fraction(0)
    for f in frames:
        pts = f.get("best_effort_timestamp")
        if pts is None or abs((pts - origin) * per_tick - expected) > max(slack, per_tick):
            raise PacketCutError(f"{path.name}: packet timestamps diverge from the decoded samples")
        n = int(f["nb_samples"])
        expected, slack = (pts - origin) * per_tick + n, Fraction(n, 2)
    positions = [(p["pts"] - origin) * per_tick for p in packets]
    if any(a >= b for a, b in zip(positions, positions[1:])):
        raise PacketCutError(f"{path.name}: packet timestamps are not strictly increasing")
    # ALAC copied from a .caf has no duration on its last packet (stts 0): its frame's length is it.
    last = int(packets[-1].get("duration") or 0) * per_tick or Fraction(int(frames[-1]["nb_samples"]))
    # The same half-frame rule for the last packet: an edit list in whole ms can end a few samples
    # past the last frame, and ffmpeg 6.1 / 7.0 stretch the packet to it (1032 or 1048 for 1024
    # samples in real downloads); the copied file keeps that duration, so it still matches.
    if not 0 < last <= Fraction(3 * int(frames[-1]["nb_samples"]), 2):
        raise PacketCutError(f"{path.name}: the last packet's duration does not fit its frame")
    length = positions[-1] + last
    return length, [p["data_hash"] for p in packets], positions


def packet_ranges(ranges: list[tuple[float, float]], rate: int, samples: int,
                  positions: list[Fraction]) -> list[tuple[int, int]]:
    """Packet index ranges [first, last) for second ranges: each side goes to the first packet
    starting at or after its exact (unrounded) sample position, so both sides of a shared
    boundary get the same packet index. See the module text for END_SLACK and OVERLAP."""
    out = []
    slack = Fraction(END_SLACK) * rate + (rate + 999) // 1000
    for start, end in ranges:
        # str(): the decimal the plan holds (3.2 s is sample 153600 exactly, a packet start), not
        # the binary float just above it, which would move the cut to the next packet.
        s, e = Fraction(str(start)) * rate, Fraction(str(end)) * rate
        if samples < e <= samples + slack:
            e = Fraction(samples)
        if not 0 <= s < e <= samples:
            raise RangeError(f"range {start:.3f}-{end:.3f}s does not fit the audio ({samples / rate:.3f}s)")
        first = 0 if s == 0 else bisect.bisect_left(positions, s)
        last = len(positions) if e == samples else bisect.bisect_left(positions, e)
        if first >= last:
            raise RangeError(f"range {start:.3f}-{end:.3f}s holds no whole audio packet")
        out.append((first, last))
    for i in range(len(out) - 1):
        (a0, a1), (b0, b1) = out[i], out[i + 1]
        if b0 < a1:
            # Same tolerance as apply.validate, with room for float rounding (0.999 - 0.998 > 0.001).
            if ranges[i][1] - ranges[i + 1][0] > OVERLAP + 1e-9 or b0 <= a0:
                raise RangeError("ranges overlap once moved to packet boundaries")
            out[i] = (a0, b0)
    return out


def _verify(path: Path, stream: dict, samples: Fraction, hashes: list[str]) -> None:
    j = _ffprobe(path, "-show_data_hash", "sha256", "-show_entries",
                 "stream=codec_type,codec_name,sample_rate,channels,time_base,duration_ts:packet=data_hash")
    outs = j.get("streams") or []
    if len(outs) != 1 or outs[0].get("codec_type") != "audio" or outs[0].get("codec_name") != stream["codec_name"]:
        raise PacketCutError(f"{path.name}: expected one {stream['codec_name']} audio stream")
    a, rate = outs[0], int(stream["sample_rate"])
    if a.get("channels") != stream["channels"] or int(a["sample_rate"]) != rate:
        raise PacketCutError(f"{path.name}: channel count or sample rate changed")
    actual = Fraction(a.get("duration_ts", 0)) * Fraction(a["time_base"]) * rate
    if actual <= 0 or abs(actual - samples) > Fraction(rate, 1000):
        raise PacketCutError(f"{path.name}: audio length differs from the packet range")
    if [p.get("data_hash") for p in j.get("packets") or []] != hashes:
        raise PacketCutError(f"{path.name}: audio packets differ from the source range")


def _move_new(src: Path, dst: Path) -> None:
    """Move ``src`` to ``dst`` unless ``dst`` exists, as one step (no check-then-move race)."""
    try:
        os.link(src, dst)
    except FileExistsError as e:
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(dst)) from e
    except OSError:
        # No hard links here (exFAT, some network mounts: EPERM / ENOTSUP / EMLINK). An exclusive
        # create still never overwrites; only the copy is not atomic, and it stays this run's file.
        with open(src, "rb") as r:
            w = open(dst, "xb")    # FileExistsError here: another run's file, left alone
            try:
                with w:            # a failure at close (ENOSPC, EFBIG) must not leave a partial dst
                    shutil.copyfileobj(r, w)
            except BaseException:
                dst.unlink(missing_ok=True)
                raise
    src.unlink()


def place(moves: list[tuple[Path, Path]], *, overwrite: bool) -> None:
    """Move staged files onto their destinations. ``overwrite`` replaces existing files; without
    it a destination that exists, even one another run created after the caller's own check,
    raises FileExistsError (filename = that destination) and leaves it untouched. On any failure
    every staged file is removed, and without ``overwrite`` so are the files this call placed."""
    placed: list[Path] = []
    try:
        for src, dst in moves:
            if overwrite:
                src.replace(dst)
            else:
                _move_new(src, dst)
            placed.append(dst)
    except BaseException:
        for d in placed if not overwrite else ():
            d.unlink(missing_ok=True)
        for src, _ in moves:
            src.unlink(missing_ok=True)
        raise


def cut_tracks(src: Path, ranges: list[tuple[float, float]], dsts: list[Path], *,
               overwrite: bool = False) -> list[Cut]:
    """Cut ``ranges`` (seconds, increasing, non-overlapping) of ``src`` into ``dsts``.

    AAC / ALAC: one segment pass at packet boundaries, each file verified packet by packet,
    written to a hidden ``.part`` file and moved into place. Other codecs: ``media.cut``."""
    if len(ranges) != len(dsts) or not ranges:
        raise ValueError("one destination per range is needed")
    for d in dsts:
        if d.exists() and not overwrite:
            raise FileExistsError(d)
    stream = audio_stream(src)
    if stream.get("codec_name") not in COPY_CODECS:
        # media.cut writes a hidden ".<stem>.part.m4a" first: remove that too when ffmpeg fails.
        written: list[Path] = []
        try:
            for (s, e), d in zip(ranges, dsts):
                try:
                    cut(src, d, s, e, overwrite=overwrite)
                finally:
                    d.with_name("." + d.stem + ".part.m4a").unlink(missing_ok=True)
                written.append(d)
        except BaseException as err:
            for d in written:
                d.unlink(missing_ok=True)
            if isinstance(err, subprocess.CalledProcessError):
                raise PacketCutError(f"ffmpeg could not encode {src.name}: exit {err.returncode}") from err
            raise
        return [Cut(s, e, "encode") for s, e in ranges]
    rate = int(stream["sample_rate"])
    per_tick = Fraction(stream["time_base"]) * rate
    samples, hashes, positions = timeline(src, stream)
    idx = packet_ranges(ranges, rate, samples, positions)
    bounds = sorted({0, len(positions), *(i for pair in idx for i in pair)})
    seg_of = {b: n for n, b in enumerate(bounds)}
    dsts[0].parent.mkdir(parents=True, exist_ok=True)
    out: list[Cut] = []
    with tempfile.TemporaryDirectory(prefix=".packetcut-", dir=dsts[0].parent) as tmp:
        work = Path(tmp)
        # The segment muxer reads the whole output path as a template: a "%" in a folder name
        # (an album called "100% Love") must be doubled.
        pattern = str(work).replace("%", "%%") + "/segment-%d.m4a"
        # The last packet gets the duration timeline() measured: without one (ALAC from a .caf) the
        # segment's edit list ends where that packet starts, and the packet is lost on the next read.
        tail = round((samples - positions[-1]) / per_tick)
        last_duration = f"setts=duration=if(eq(N\\,{len(positions) - 1})\\,{tail}\\,DURATION)"
        _ffmpeg("-i", src, "-map", f"0:{stream['index']}", "-map_metadata", "-1", "-map_chapters", "-1",
                "-c:a", "copy", "-bsf:a", last_duration, "-f", "segment", "-segment_format", "ipod",
                "-segment_format_options", f"movie_timescale={rate}", "-reset_timestamps", "1",
                "-break_non_keyframes", "1", "-segment_frames", ",".join(map(str, bounds[1:])),
                pattern)
        if len(list(work.glob("segment-*.m4a"))) != len(bounds) - 1:
            raise PacketCutError("ffmpeg made an unexpected number of packet segments")
        # Every file is written and verified as a hidden .part first; only when all of them pass
        # are they moved into place, so a failure leaves none of this source's files behind.
        parts: list[Path] = []
        try:
            for (first, last), d in zip(idx, dsts):
                seg = work / f"segment-{seg_of[first]}.m4a"
                opts = ["-map_metadata", "-1", "-map_chapters", "-1", "-c:a", "copy",
                        "-movie_timescale", str(rate), "-movflags", "+faststart"]
                priming = max(0, -round(positions[0])) if first == 0 else 0
                if priming:
                    # Resetting segment timestamps makes AAC priming audible unless the edit is restored.
                    opts += ["-bsf:a", f"setts=pts=PTS-{priming}:dts=DTS-{priming}", "-use_editlist", "1"]
                part = d.with_name("." + d.stem + ".part.m4a")
                part.unlink(missing_ok=True)
                parts.append(part)
                _ffmpeg("-i", seg, "-map", "0:a:0", *opts, part)
                start = Fraction(0) if first == 0 else positions[first]
                end = Fraction(samples) if last == len(positions) else positions[last]
                _verify(part, stream, end - start, hashes[first:last])
                out.append(Cut(float(start / rate), float(end / rate), "packets"))
        except BaseException:
            for part in parts:
                part.unlink(missing_ok=True)
            raise
        place(list(zip(parts, dsts)), overwrite=overwrite)
    return out
