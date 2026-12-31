"""A checkpointer a team could have written for a store of its own, from LangGraph's documented base class alone."""

import json
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from typing import Any

from langgraph.checkpoint.base import WRITES_IDX_MAP, BaseCheckpointSaver, CheckpointTuple


class CountingSaver(BaseCheckpointSaver):
    """Keeps the base class's whole numbers as versions, and each checkpoint in one piece."""

    def __init__(self, path: str) -> None:
        super().__init__()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        # LangGraph saves from threads of its own.
        self.lock = threading.RLock()
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS points (thread, ns, id, parent, kind, body BLOB, meta, PRIMARY KEY (thread, ns, id));
            CREATE TABLE IF NOT EXISTS writes (thread, ns, id, task, idx, path, channel, kind, body BLOB, PRIMARY KEY (thread, ns, id, task, idx));
        """)

    @staticmethod
    def _place(config: Any) -> tuple[str, str]:
        return config["configurable"]["thread_id"], config["configurable"].get("checkpoint_ns", "")

    def put(self, config: Any, checkpoint: Any, metadata: Any, new_versions: Any) -> Any:
        assert all(type(v) is int for v in checkpoint["channel_versions"].values()), checkpoint["channel_versions"]
        place = self._place(config)
        parent = config["configurable"].get("checkpoint_id")
        row = (*place, checkpoint["id"], parent, *self.serde.dumps_typed(checkpoint), json.dumps(metadata))
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO points VALUES (?, ?, ?, ?, ?, ?, ?)", row)
        return {"configurable": {"thread_id": place[0], "checkpoint_ns": place[1], "checkpoint_id": checkpoint["id"]}}

    def put_writes(self, config: Any, writes: Sequence[tuple[str, Any]], task_id: str, task_path: str = "") -> None:
        key = (*self._place(config), config["configurable"]["checkpoint_id"], task_id)
        with self.lock:
            for i, (channel, value) in enumerate(writes):
                how = "REPLACE" if channel in WRITES_IDX_MAP else "IGNORE"
                row = (*key, WRITES_IDX_MAP.get(channel, i), task_path, channel, *self.serde.dumps_typed(value))
                self.db.execute(f"INSERT OR {how} INTO writes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", row)

    def list(self, config: Any, *, filter: Any = None, before: Any = None, limit: int | None = None) -> Iterator[CheckpointTuple]:  # noqa: A002
        with self.lock:
            found = list(self._list(config, filter, before, limit))
        yield from found

    def _list(self, config: Any, wanted: Any, before: Any, limit: int | None) -> Iterator[CheckpointTuple]:
        thread, ns = self._place(config)
        at = config["configurable"].get("checkpoint_id")
        until = before["configurable"]["checkpoint_id"] if before else None
        query = "SELECT id, parent, kind, body, meta FROM points WHERE thread = ? AND ns = ? AND id = ifnull(?, id) AND id < ifnull(?, 'g') ORDER BY id DESC"
        for point, parent, kind, body, meta in self.db.execute(query, (thread, ns, at, until)).fetchall():
            metadata = json.loads(meta)
            if any(metadata.get(k) != v for k, v in (wanted or {}).items()):
                continue
            if limit is not None and (limit := limit - 1) < 0:
                return
            checkpoint = self.serde.loads_typed((kind, body))
            rows = self.db.execute("SELECT task, channel, kind, body FROM writes WHERE thread = ? AND ns = ? AND id = ? ORDER BY path, task, idx", (thread, ns, point))
            pending = [(task, channel, self.serde.loads_typed((k, b))) for task, channel, k, b in rows]
            place = {"thread_id": thread, "checkpoint_ns": ns}
            yield CheckpointTuple(
                {"configurable": {**place, "checkpoint_id": point}},
                checkpoint,
                metadata,
                {"configurable": {**place, "checkpoint_id": parent}} if parent else None,
                pending,
            )

    def get_tuple(self, config: Any) -> CheckpointTuple | None:
        return next(self.list(config, limit=1), None)

    async def aget_tuple(self, config: Any) -> CheckpointTuple | None:
        return self.get_tuple(config)

    async def alist(self, config: Any, **options: Any) -> Any:
        for found in self.list(config, **options):
            yield found

    async def aput(self, *args: Any) -> Any:
        return self.put(*args)

    async def aput_writes(self, config: Any, writes: Sequence[tuple[str, Any]], task_id: str, task_path: str = "") -> None:
        self.put_writes(config, writes, task_id, task_path)
