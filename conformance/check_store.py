"""What upstream's store tests leave out: values JSON cannot carry, and the cause of a refused namespace factory."""

import asyncio
import datetime
import sys
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent / "shim"))

from deepagents.backends.store import StoreBackend
from langgraph.store.base import Item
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
    check_namespaces()
    check_surrogates()
    check_malformed()
    check_encodings()
    check_missing_graph()


def backend(store) -> StoreBackend:
    return StoreBackend(namespace=lambda _: ("fs",), store=store)


def keys(store) -> list[str]:
    return [item.key for item in store.search(("fs",), limit=100)]


def check_namespaces() -> None:
    """The store gets the factory's own object, so it refuses what it would refuse without Blood."""
    for factory in (lambda _: ["fs"], lambda _: {"fs": 1}, lambda _: (part for part in ("fs", "b"))):
        store = InMemoryStore()
        error = raised(lambda: StoreBackend(namespace=factory, store=store).write("/a", "x"))
        assert type(error) is TypeError and not any(store._data.values()), error


def check_surrogates() -> None:
    store = InMemoryStore()
    files = backend(store)
    calls = [
        lambda p: files.write(p, "x"), files.read, files.ls, files.delete, lambda p: files.edit(p, "x", "y"),
        lambda p: files.grep("x", p), lambda p: files.glob("*", p), lambda p: files.upload_files([(p, b"x")]),
        lambda p: files.download_files([p]), lambda p: asyncio.run(files.awrite(p, "x")),
        lambda p: asyncio.run(files.adelete(p)),
    ]
    for path in ("/a\ud800", "/a\udcff.txt", "/a\ud83d\ude00"):
        for call in calls:
            assert type(raised(lambda: call(path))) is UnicodeEncodeError
    assert keys(store) == []

    for key in ("/d/\ud800.txt", "/d/ok.txt", "/d\ud800", "/ok.txt"):
        store.put(("fs",), key, {"content": "x"})
    listed = files.ls("/")
    assert [entry["path"] for entry in listed.entries] == ["/d/", "/ok.txt"] and "left out 1 name(s)" in listed.error
    assert [match["path"] for match in files.glob("**/*.txt").matches] == ["/d/ok.txt", "/ok.txt"]
    assert files.read("/d/ok.txt").error is None
    for near in ("/d\ufffd", "/d/\ufffd.txt"):
        assert files.delete(near).error is not None and files.read(near).error is not None
    assert len(keys(store)) == 4
    assert files.delete("/d").error is None
    assert keys(store) == ["/d\ud800", "/ok.txt"]

    store.put(("fs",), "/text", {"content": "\ufffd"})
    store.put(("fs",), "/odd", {"content": "\ud800"})
    for old, path in (("\ud800", "/text"), ("\ufffd", "/odd")):
        assert type(raised(lambda: files.edit(path, old, "X"))) is UnicodeEncodeError
    assert store.get(("fs",), "/text").value == {"content": "\ufffd"} and store.get(("fs",), "/odd").value == {"content": "\ud800"}
    assert [match["path"] for match in files.glob("ok.txt").matches] == ["/ok.txt"]


class Loose(InMemoryStore):
    """A store whose search also returns an item of its own."""

    def __init__(self, value) -> None:
        super().__init__()
        self.extra = value

    def search(self, *args, **kwargs):
        now = datetime.datetime(2020, 1, 1)
        extra = Item(value={}, key="/other/bad", namespace=("fs",), created_at=now, updated_at=now)
        extra.value = self.extra
        return [*super().search(*args, **kwargs), extra]


def check_malformed() -> None:
    class Gone:
        def get(self, _):
            raise RuntimeError("boom")

    for value, kind in (("text", AttributeError), (None, AttributeError), (Gone(), RuntimeError)):
        store = Loose(value)
        files = backend(store)
        files.write("/a", "x")
        assert [entry["path"] for entry in files.ls("/").entries] == ["/a", "/other/"]
        assert files.ls("/zzz").entries == []
        assert type(raised(lambda: files.ls("/other"))) is kind and type(raised(lambda: files.grep("x"))) is kind
        assert files.delete("/a").error is None and keys(store) == ["/other/bad"]

    store = InMemoryStore()
    files = backend(store)
    store.put(("fs",), "/k", {("t",): 1, "content": "ok"})
    assert files.read("/k").file_data["content"] == "ok" and files.grep("ok").matches[0]["path"] == "/k"
    store.put(("fs",), "/none", {1: "x", ("t",): 2, "\ud800": 3})
    assert files.read("/none").error == "Store item does not contain valid content field. Got: dict_keys([1, ('t',), '\\ud800'])"
    assert [entry["path"] for entry in files.ls("/").entries] == ["/k"]


def check_encodings() -> None:
    store = InMemoryStore()
    files = backend(store)
    for encoding in (None, 5, True, ["base64"], b"x", "\ud800"):
        store.put(("fs",), "/f", {"content": "ab", "encoding": encoding})
        assert files.read("/f").file_data["encoding"] == encoding
        assert asyncio.run(files.aread("/f")).file_data["encoding"] == encoding
        assert files.edit("/f", "a", "c").error is None
        assert asyncio.run(files.aedit("/f", "c", "d")).error is None
        value = store.get(("fs",), "/f").value
        assert value["content"] == "db" and value["encoding"] == encoding and type(value["encoding"]) is type(encoding)
    files.write("/f", "z")
    assert store.get(("fs",), "/f").value["encoding"] == "utf-8"


def check_missing_graph() -> None:
    """`except` catches subclasses too."""

    class NoStore(KeyError):
        pass

    class NoField(AttributeError):
        pass

    def fail(error):
        raise error

    with patch("deepagents.backends.store.get_store", lambda: fail(NoStore("x"))):
        error = raised(lambda: StoreBackend(namespace=lambda _: ("fs",)).ls("/"))
    assert type(error) is RuntimeError and str(error).startswith("StoreBackend must be used inside"), error
    error = raised(lambda: StoreBackend(namespace=lambda _: fail(NoField("x")), store=InMemoryStore()).ls("/"))
    assert type(error) is RuntimeError and type(error.__cause__) is NoField, error


if __name__ == "__main__":
    main()
