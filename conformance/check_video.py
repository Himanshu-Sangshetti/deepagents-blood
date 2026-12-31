"""Compare video reads with upstream on real clips.

The child process runs once against upstream and once against the Blood shim; the parent asserts they answer
identically, JPEG bytes and decoder errors included. Where the machine has FFmpeg, the decoder of a Blood program reads
the same clips and windows too: the same frames and errors, and pictures that look the same, since its FFmpeg is not the
one PyAV brings. No network calls.

    .venv/bin/python conformance/check_video.py
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
UPSTREAM = HERE.parent / ".upstream/repo/libs/deepagents"
SHIM = HERE / "shim"

WINDOWS = [
    (0, 1000, 0.5), (0, 1000, 25), (0, 3, 1), (1.5, 2, 2), (0.0005, 0.001, 3), (7, 100, 0.7), (50, 5, 1),
    (-1, 1, 1), (0, 0, 1), (0, 1, 0), (-0.25, -1, -2), (0, 1e9, 0.5),
]


def clip(path: Path, codec: str, frames: int, rate: int, size: tuple[int, int], fmt: str | None = None, options: dict[str, str] | None = None) -> None:
    import av
    from PIL import Image

    container = av.open(str(path), mode="w", format=fmt, options=options or {})
    stream = container.add_stream(codec, rate=rate)
    stream.width, stream.height, stream.pix_fmt = *size, "yuv420p"
    for i in range(frames):
        frame = av.VideoFrame.from_image(Image.new("RGB", size, ((i * 8) % 255, 128, 64)))
        frame.pts = i
        for packet in stream.encode(frame):
            container.mux(packet)
    for packet in stream.encode():
        container.mux(packet)
    container.close()


def tone(path: Path) -> None:
    import av

    container = av.open(str(path), mode="w")
    stream = container.add_stream("aac", rate=48000, layout="stereo")
    frame = av.AudioFrame(format="fltp", layout="stereo", samples=1024)
    for plane in frame.planes:
        plane.update(bytes(plane.buffer_size))
    frame.sample_rate, frame.pts, frame.time_base = 48000, 0, Fraction(1, 48000)
    for packet in [*stream.encode(frame), *stream.encode()]:
        container.mux(packet)
    container.close()


def make_clips(root: Path) -> None:
    clip(root / "small.mp4", "libx264", 40, 5, (32, 32))
    clip(root / "clip.mkv", "libx264", 30, 10, (64, 48))
    clip(root / "clip.webm", "libvpx", 30, 7, (48, 32))
    clip(root / "offset.ts", "libx264", 30, 5, (32, 32), "mpegts")
    clip(root / "long.mp4", "libx264", 300, 2, (32, 32))
    clip(root / "big.mp4", "libx264", 3, 1, (2218, 1440))
    clip(root / "wide.avi", "mpeg4", 3, 1, (4100, 16))
    tone(root / "audio.mp4")
    (root / "broken.mp4").write_bytes(b"not a video at all")
    (root / "cut.mp4").write_bytes((root / "small.mp4").read_bytes()[:900])


def digest(value: Any) -> Any:
    if isinstance(value, str) and len(value) > 200:
        return f"sha256:{hashlib.sha256(value.encode()).hexdigest()} {len(value)}"
    if isinstance(value, dict):
        return {k: digest(v) for k, v in value.items() if k != "id"}
    if isinstance(value, list):
        return [digest(v) for v in value]
    return value


def extracted(root: Path) -> list[Any]:
    from deepagents.middleware._video import extract_video_frames

    out = []
    for path in sorted(root.iterdir()):
        for offset, duration, rate in WINDOWS:
            try:
                got: Any = extract_video_frames(path.read_bytes(), offset_seconds=offset, duration_seconds=duration, sampling_rate=rate)
            except Exception as error:  # noqa: BLE001  # The error is what is compared.
                got = [type(error).__name__, str(error)]
            out.append(["extract", path.name, offset, duration, rate, digest(got)])
    return out


def agent_runs(root: Path) -> list[Any]:
    from deepagents.graph import create_deep_agent
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    class Model(GenericFakeChatModel):
        def bind_tools(self, tools: Any, **_kwargs: Any) -> Any:
            read = next(t for t in tools if getattr(t, "name", None) == "read_file")
            schema = read.args_schema if isinstance(read.args_schema, dict) else read.args_schema.model_json_schema()
            seen.append([read.description, [schema["properties"][key]["description"] for key in ("offset", "limit")]])
            return self

    out = []
    for name in ["small.mp4", "clip.mkv", "broken.mp4"]:
        for args in [{}, {"offset": 2, "limit": 3}, {"offset": -4, "limit": 1}, {"limit": 0}, {"limit": -3}]:
            seen: list[Any] = []
            call = {"name": "read_file", "args": {"file_path": f"/{name}", **args}, "id": "v"}
            agent = create_deep_agent(model=Model(messages=iter([AIMessage(content="", tool_calls=[call]), AIMessage(content="done")])))
            data = base64.b64encode((root / name).read_bytes()).decode()
            files = {f"/{name}": {"content": data, "encoding": "base64", "created_at": "2026-01-01", "modified_at": "2026-01-01"}}
            result = agent.invoke({"messages": [("user", "go")], "files": files})
            said = [[m.type, m.content, m.additional_kwargs, getattr(m, "status", None)] for m in result["messages"][1:]]
            out.append(["agent", name, args, digest(said), seen[0]])
    return out


def video_probe() -> str | None:
    """The program that reads videos as `deepagents run` does, or None where there is no FFmpeg for it."""
    built = os.environ.get("DEEPAGENTS_VIDEO_PROBE")
    if not built:
        built = str(HERE.parent / "build/video-probe")
        subprocess.run(["blood", "build", "deepagents.video_probe.main", "-o", built], cwd=HERE.parent, check=True, capture_output=True)
    said = subprocess.run([built], capture_output=True, text=True, check=True).stdout.strip()
    return built if said == "available" else None


def picture(block: dict[str, Any]) -> Any:
    from PIL import Image

    return Image.open(io.BytesIO(base64.b64decode(block["base64"]))).convert("RGB")


def same_picture(want: dict[str, Any], got: dict[str, Any]) -> bool:
    from PIL import ImageChops, ImageStat

    a, b = picture(want), picture(got)
    return a.size == b.size and max(ImageStat.Stat(ImageChops.difference(a, b)).mean) <= 2.0


def program(root: Path) -> None:
    """`deepagents run` with `VIDEO=1` sends what upstream with its video packages sends."""
    import check_run as run
    from deepagents.middleware import filesystem

    filesystem.video_dependencies_available = lambda: True
    for name in ["small.mp4", "clip.mkv", "broken.mp4", "audio.mp4"]:
        for args in [{}, {"offset": 2, "limit": 3}, {"limit": 0}]:
            replies = [run.calls(run.call("read_file", {"file_path": f"/{name}", **args}))]
            seen = []
            for side in (run.python, run.blood):

                def with_clip(folder: Path, url: str, env: dict, side: Any = side) -> Any:
                    (folder / name).write_bytes((root / name).read_bytes())
                    return side(folder, url, env)

                seen.append(run.observe(with_clip, {"VIDEO": "1"}, replies))
            want, got = seen
            where = run.report.divergence(want["requests"], got["requests"])
            if where or want["answer"] != got["answer"]:
                raise SystemExit(f"deepagents run reading {name} {args}: {where or (want['answer'], got['answer'])}")
            if name == "small.mp4" and not args:
                assert "data:image/jpeg" in json.dumps(got["requests"][-1]), "the model got no frames"


def native(root: Path, probe: str) -> int:
    """Every clip and window a read can ask for, on PyAV and Pillow and on the Blood program."""
    from deepagents.middleware._video import extract_video_frames

    bad = reads = 0
    for path in sorted(root.iterdir()):
        for window in WINDOWS:
            offset, duration, rate = window
            if offset < 0 or duration <= 0 or rate <= 0:
                continue
            reads += 1
            try:
                want: Any = {"blocks": extract_video_frames(path.read_bytes(), offset_seconds=offset, duration_seconds=duration, sampling_rate=rate)}
            except Exception as error:  # noqa: BLE001  # The error is what is compared.
                want = {"error": str(error)}
            done = subprocess.run([probe, str(path), *map(str, window)], capture_output=True, text=True, check=False, timeout=60)
            got = json.loads(done.stdout) if done.returncode == 0 else {"error": done.stderr}
            same = want == got or (
                "blocks" in want and "blocks" in got and len(want["blocks"]) == len(got["blocks"])
                and all(w == g or (w["type"] == g["type"] == "image" and same_picture(w, g)) for w, g in zip(want["blocks"], got["blocks"]))
            )
            if not same:
                bad += 1
                print(f"native {path.name} {window}: upstream {str(digest(want))[:400]}\n  blood {str(digest(got))[:400]}")
    if bad:
        raise SystemExit(f"{bad} of {reads} native video reads differ")
    return reads


def outputs(root: Path) -> list[Any]:
    return extracted(root) + agent_runs(root)


def child(package: Path, root: Path) -> list[Any]:
    env = {**os.environ, "PYTHONPATH": str(package)}
    done = subprocess.run([sys.executable, __file__, "--child", str(root)], env=env, capture_output=True, text=True, check=False)
    if done.returncode:
        raise SystemExit(done.stderr[-4000:])
    return json.loads(done.stdout)


def main() -> None:
    if sys.argv[1:2] == ["--child"]:
        print(json.dumps(outputs(Path(sys.argv[2])), default=repr))
        return
    if sys.argv[1:2] == ["--native"]:
        print(f"video: {native(Path(sys.argv[2]), sys.argv[3])} reads of the Blood program match upstream")
        program(Path(sys.argv[2]))
        return
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        make_clips(root)
        upstream, blood = child(UPSTREAM, root), child(SHIM, root)
        probe = video_probe()
        if probe:
            (root / "empty.mp4").write_bytes(b"")
            done = subprocess.run([sys.executable, __file__, "--native", str(root), probe], env={**os.environ, "PYTHONPATH": str(UPSTREAM)}, check=False)
            if done.returncode:
                raise SystemExit(done.returncode)
    differ = [(u, b) for u, b in zip(upstream, blood, strict=True) if u != b]
    for u, b in differ[:6]:
        print("upstream:", json.dumps(u)[:900], "\nblood:   ", json.dumps(b)[:900])
    if differ:
        raise SystemExit(f"{len(differ)} of {len(upstream)} video reads differ")
    print(f"video: {len(upstream)} reads match upstream")


if __name__ == "__main__":
    main()
