#!/usr/bin/env python3
"""Throw damaged and hostile videos at the decoder boundary; nothing may crash, hang or open another file.

`native/video.c` is built with AddressSanitizer and UndefinedBehaviorSanitizer and given mutants of small clips. The Blood
program then reads some of them, so that its side of the boundary is run too. The stub that builds without FFmpeg is
compiled and asked as well.

    fuzz_video.py [--mutants N] [--seed N]     (needs the conformance venv and the video probe)
"""

from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))

from check_video import clip, make_clips, video_probe  # noqa: E402

BATCH = 25


def mutant(seed: bytes, other: bytes, rng: random.Random) -> bytes:
    data = bytearray(seed)
    for _ in range(rng.randint(1, 4)):
        at = rng.randrange(len(data) + 1)
        kind = rng.randrange(6)
        if kind == 0 and data:
            for _ in range(rng.randint(1, 16)):
                data[rng.randrange(len(data))] ^= 1 << rng.randrange(8)
        elif kind == 1:
            data[at : at + 4] = rng.choice([b"\0\0\0\0", b"\xff\xff\xff\xff", b"\x7f\xff\xff\xff", b"\0\0\x20\0", rng.randbytes(4)])
        elif kind == 2:
            del data[at : at + rng.randint(1, 500)]
        elif kind == 3:
            data[at:at] = rng.randbytes(rng.randint(1, 200))
        elif kind == 4:
            data = data[:at]
        else:
            data[at:at] = other[rng.randrange(len(other)) :][: rng.randint(1, 800)]
    return bytes(data)


def build(out: Path, *flags: str) -> Path:
    command = [os.environ.get("CC", "clang"), "-g", "-O1", "-Wall", "-Wextra", "-Werror", *flags, str(REPO / "native/video.c"), str(HERE / "fuzz_video.c"), "-lm", "-ldl", "-lpthread", "-o", str(out)]
    subprocess.run(command, check=True)
    return out


def decoded(harness: Path, files: list[Path]) -> None:
    env = {**os.environ, "ASAN_OPTIONS": "detect_leaks=1:allocator_may_return_null=1", "UBSAN_OPTIONS": "halt_on_error=1"}
    try:
        done = subprocess.run([str(harness), *map(str, files)], env=env, capture_output=True, timeout=120, check=False)
    except subprocess.TimeoutExpired as error:
        raise SystemExit(f"the decoder hung: {(error.stderr or b'')[-600:]!r}") from None
    if done.returncode:
        raise SystemExit(f"the decoder failed with {done.returncode}: {done.stderr.decode(errors='replace')[-4000:]}")


DASH = (
    '<?xml version="1.0"?><MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT6S" '
    'profiles="urn:mpeg:dash:profile:isoff-main:2011"><Period><AdaptationSet mimeType="video/mp4">'
    '<Representation id="1" bandwidth="1"><SegmentList><SegmentURL media="{}"/></SegmentList></Representation>'
    "</AdaptationSet></Period></MPD>"
)
HLS = "#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:10,\n{}\n#EXT-X-ENDLIST\n"


def names_others(probe: str, root: Path, clips: Path) -> None:
    """A file that names another file or an address does not get it opened."""
    asked: list[str] = []

    class Server(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append(self.path)
            self.send_error(404)

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    secret = root / "secret.mp4"
    clip(secret, "libx264", 12, 2, (32, 32), options={"movflags": "frag_keyframe+empty_moov+default_base_moof"})
    named = root / "named.mp4"
    address = f"http://127.0.0.1:{server.server_port}/internal"
    for manifest in [DASH, HLS, "ffconcat version 1.0\nfile '{}'\n"]:
        for target in [str(secret), f"file:{secret}", f"file://{secret}", address]:
            named.write_text(manifest.format(target))
            done = subprocess.run([probe, str(named), "0", "6", "0.5"], capture_output=True, text=True, timeout=60, check=True)
            assert "error" in json.loads(done.stdout), (manifest[:20], target, done.stdout[:400])
    server.shutdown()
    assert not asked, asked


def main() -> None:
    args = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    args.add_argument("--mutants", type=int, default=300)
    args.add_argument("--seed", type=int, default=0)
    given = args.parse_args()
    rng = random.Random(given.seed)
    probe = video_probe()
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        stub = build(root / "stub", "-DDEEPAGENTS_NO_FFMPEG")
        assert subprocess.run([str(stub)], capture_output=True, text=True, check=True).stdout == "missing\n"
        if probe is None:
            print("fuzz_video: no FFmpeg here; only the stub was built")
            return
        try:
            harness = build(root / "harness", "-fsanitize=address,undefined", "-fno-sanitize-recover=all")
        except subprocess.CalledProcessError:
            print("fuzz_video: the sanitizers are not installed (scripts/setup.sh); running without them")
            harness = build(root / "harness")
        clips = root / "clips"
        clips.mkdir()
        make_clips(clips)
        seeds = [path.read_bytes() for path in sorted(clips.iterdir()) if path.name != "big.mp4"]
        files = []
        for i in range(given.mutants):
            path = root / f"mutant-{i}"
            path.write_bytes(mutant(rng.choice(seeds), rng.choice(seeds), rng))
            files.append(path)
        for start in range(0, len(files), BATCH):
            decoded(harness, files[start : start + BATCH])
        decoded(harness, sorted(clips.iterdir()))
        for path in files[: given.mutants // 5]:
            done = subprocess.run([probe, str(path), "0", "20", "1"], capture_output=True, text=True, timeout=60, check=False)
            assert done.returncode == 0, (path.name, given.seed, done.returncode, done.stderr[-2000:])
            json.loads(done.stdout)
        names_others(probe, root, clips)
        # A seek past the last integer is an error, not a trap.
        done = subprocess.run([probe, str(clips / "small.mp4"), "9000000000000000000", "6", "0.5"], capture_output=True, text=True, timeout=60, check=False)
        assert done.returncode == 0 and "error" in json.loads(done.stdout), (done.returncode, done.stdout[:400], done.stderr[-800:])
    print(f"fuzz_video: {given.mutants} damaged videos, none of them crashed the decoder")


if __name__ == "__main__":
    main()
