"""`deepagents.middleware._video`, answered by Blood. PyAV and Pillow only decode and encode here."""

from __future__ import annotations

import base64
import contextlib
import functools
import importlib.util
import io
import logging
import time
from typing import Any

from deepagents import _blood, _stubs

__getattr__ = _stubs.attribute(__name__)
logger = logging.getLogger(__name__)


def _call(name: str, /, **params: Any) -> Any:
    return _blood.call(f"middleware.video.{name}", **params)


globals().update(_call("constants"))


class VideoExtractionError(RuntimeError):
    """Raised when PyAV cannot produce frames for the requested window."""


@functools.lru_cache(maxsize=1)
def video_dependencies_available() -> bool:
    """Return whether the optional video dependencies appear to be installed."""
    try:
        found = [importlib.util.find_spec("av") is not None, importlib.util.find_spec("PIL.Image") is not None]
    except (ImportError, ValueError):
        logger.warning("Video dependency probe failed; treating the [video] extra as unavailable.", exc_info=True)
        return _call("available", failed=True, found=[])
    return _call("available", failed=False, found=found)


def _limits() -> dict[str, Any]:
    return {key: globals()[key] for key in ("MAX_VIDEO_SAMPLED_FRAMES", "MAX_VIDEO_EMITTED_BYTES", "MAX_VIDEO_DECODE_SECONDS")}


def _import_av() -> Any:
    """Import PyAV lazily so the dep stays optional."""
    import av

    return av


def _video_backend_error_types(av: Any) -> tuple[type[BaseException], ...]:
    """The backend failures that surface as `VideoExtractionError`."""
    errors: list[type[BaseException]] = [OSError]
    for name in ("FFmpegError", "InvalidDataError"):
        error_type = getattr(getattr(av, "error", None), name, None)
        if isinstance(error_type, type) and issubclass(error_type, BaseException) and not issubclass(error_type, tuple(errors)):
            errors.append(error_type)
    return tuple(errors)


class _Decoder:
    """The operations Blood samples frames through. The last decoder error is kept as the cause."""

    def __init__(self, errors: tuple[type[BaseException], ...], frames: Any = None, content: bytes = b"") -> None:
        self.errors = errors
        self.content = content
        self.frames = None if frames is None else iter(frames)
        self.frame: Any = None
        self.cause: BaseException | None = None
        self.av: Any = None
        self.container: Any = None
        self.video: Any = None

    def close(self) -> None:
        if self.container is not None:
            self.container.close()

    def failed(self, error: BaseException, key: str = "failed") -> dict[str, str]:
        self.cause = error
        return {key: str(error)}

    def stream(self, _params: Any, _next: Any) -> dict[str, Any]:
        try:
            self.av = _import_av()
        except ImportError as error:
            return self.failed(error, "missing")
        self.errors = _video_backend_error_types(self.av)
        try:
            self.container = self.av.open(io.BytesIO(self.content))
        except self.errors as error:
            return self.failed(error, "open_failed")
        try:
            self.video = next((s for s in self.container.streams if s.type == "video"), None)
            if self.video is None:
                return {"no_stream": True}
            time_base = self.video.time_base
            start = getattr(self.video, "start_time", None)
            return {
                "time_base": None if time_base is None else float(time_base),
                "start_time": None if start is None else int(start),
            }
        except self.errors as error:
            return self.failed(error)

    def seek(self, params: dict[str, Any], _next: Any) -> Any:
        try:
            self.container.seek(params["pts"], any_frame=False, backward=True, stream=self.video)
        except self.errors as error:
            return self.failed(error)
        return None

    def next(self, _params: Any, _next: Any) -> Any:
        try:
            if self.frames is None:
                self.frames = iter(self.container.decode(self.video))
            self.frame = next(self.frames)
        except StopIteration:
            return None
        except self.errors as error:
            return self.failed(error)
        pts = getattr(self.frame, "pts", None)
        at = None if pts is not None else getattr(self.frame, "time", None)
        return {"pts": None if pts is None else float(pts), "time": None if at is None else float(at), "now": time.monotonic()}

    def encode(self, _params: Any, _next: Any) -> dict[str, str]:
        try:
            jpeg = _encode_jpeg(self.frame)
        except self.errors as error:
            return self.failed(error)
        return {"jpeg": base64.b64encode(jpeg).decode("ascii")}

    def ask(self, name: str, /, **params: Any) -> list[Any]:
        host = _blood.Host()
        host.operations = {
            "video.stream": self.stream,
            "video.seek": self.seek,
            "video.next": self.next,
            "video.encode": self.encode,
            "video.now": lambda _params, _next: time.monotonic(),
        }
        reply = _blood.call(f"middleware.video.{name}", host=host, **params, **_limits())
        if "error" in reply:
            raise VideoExtractionError(reply["error"]) from self.cause
        return reply["blocks"]


def extract_video_frames(content: bytes, *, offset_seconds: float, duration_seconds: float, sampling_rate: float) -> list[Any]:
    """Decode sampled frames from a video byte payload."""
    window = {"offset_seconds": offset_seconds, "duration_seconds": duration_seconds, "sampling_rate": sampling_rate}
    if refused := _call("check_window", **window):
        raise VideoExtractionError(refused)
    decoder = _Decoder((OSError,), content=content)
    with contextlib.closing(decoder):
        return decoder.ask("extract", **window)


def _sample_frames_in_window(
    decoded_frames: Any,
    *,
    offset_seconds: float,
    duration_seconds: float,
    sampling_rate: float,
    time_base: float,
    stream_start_seconds: float = 0.0,
    deadline_seconds: float | None = None,
    decode_error_types: tuple[type[BaseException], ...] = (),
) -> list[Any]:
    """Pick JPEG+timestamp content blocks for frames inside the requested window."""
    return _Decoder(decode_error_types, frames=decoded_frames).ask(
        "sample",
        offset_seconds=offset_seconds,
        duration_seconds=duration_seconds,
        sampling_rate=sampling_rate,
        time_base=time_base,
        stream_start_seconds=stream_start_seconds,
        deadline_seconds=deadline_seconds,
    )


def _validate_dimensions(width: int, height: int) -> None:
    if refused := _call("check_dimensions", width=width, height=height):
        raise VideoExtractionError(refused)


def _encode_jpeg(frame: Any) -> bytes:
    """Encode a decoded PyAV frame as JPEG bytes via Pillow."""
    from PIL import Image

    width, height = getattr(frame, "width", None), getattr(frame, "height", None)
    if width is not None and height is not None:
        _validate_dimensions(int(width), int(height))
    img = frame.to_image() if hasattr(frame, "to_image") else Image.fromarray(frame.to_ndarray(format="rgb24"))
    _validate_dimensions(*img.size)
    if _call("needs_downscale", width=img.size[0], height=img.size[1]):
        img = img.copy()
        img.thumbnail((MAX_VIDEO_OUTPUT_WIDTH, MAX_VIDEO_OUTPUT_HEIGHT), Image.Resampling.LANCZOS)  # noqa: F821
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=_JPEG_QUALITY)  # noqa: F821
    return buf.getvalue()
