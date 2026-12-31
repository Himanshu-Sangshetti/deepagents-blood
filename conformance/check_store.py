"""What upstream's store tests leave out: values JSON cannot carry, and the cause of a refused namespace factory."""

import datetime
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "shim"))

from deepagents.backends.store import StoreBackend
from langgraph.store.memory import InMemoryStore


def raised(function) -> Exception:
    try:
        function()
    except Exception as error:  # noqa: BLE001
        return error
    raise AssertionError("nothing was raised")


def main() -> None:
    store = InMemoryStore()
    files = StoreBackend(namespace=lambda _: ("fs",), store=store)
    store.put(("fs",), "/a.txt", {"content": "x", "created_at": datetime.datetime(2020, 1, 1), "extra": b"\xff"})
    assert [entry["path"] for entry in files.ls("/").entries] == ["/a.txt"]
    assert files.read("/a.txt").file_data == {"content": "x", "encoding": "utf-8"}

    store.put(("fs",), "/tuple.txt", {"content": ("x", "y")})
    error = raised(lambda: files.read("/tuple.txt"))
    assert type(error) is TypeError and str(error).endswith("got tuple."), error

    error = raised(lambda: StoreBackend(namespace=lambda _: ("a", uuid.UUID(int=1)), store=store).ls("/"))
    assert type(error) is TypeError and str(error).endswith("index 1 must be a string, got UUID."), error

    error = raised(lambda: StoreBackend(namespace=lambda runtime: (runtime.context,), store=store).ls("/"))
    assert type(error) is RuntimeError and type(error.__cause__) is AttributeError, error

    bare = StoreBackend(namespace=lambda _: "fs", store=store)
    assert bare.write("/b.txt", "y").error is None and bare.read("/b.txt").file_data["content"] == "y"


if __name__ == "__main__":
    main()
