"""Memory pruning adds the summary embedding before deleting the old ones, and a vector-store failure stays inside."""

from pathlib import Path

from pilot.memory.store import MemoryStore


class _Collection:
    def __init__(self, ids: list[str], *, fail_on: str = "") -> None:
        self.ids = set(ids)
        self.calls: list[str] = []
        self.fail_on = fail_on

    def add(self, documents, metadatas, ids) -> None:
        self.calls.append("add")
        if self.fail_on == "add":
            raise RuntimeError("invented vector store failure")
        self.ids.update(ids)

    def delete(self, ids) -> None:
        self.calls.append("delete")
        if self.fail_on == "delete":
            raise RuntimeError("invented vector store failure")
        self.ids.difference_update(ids)


async def _store(tmp_path: Path) -> MemoryStore:
    store = MemoryStore(
        checkpoint_interval_seconds=0,
        pruning_interval_seconds=0,
        db_file=tmp_path / "memory.db",
        semantic_search=False,
    )
    await store.initialize()
    return store


async def _history_inputs(store: MemoryStore) -> list[str]:
    async with store._pool.write() as db:
        cursor = await db.execute("SELECT user_input FROM action_history ORDER BY id")
        rows = await cursor.fetchall()
        await cursor.close()
    return [row[0] for row in rows]


async def test_summary_is_added_first_and_old_embeddings_deleted_second(tmp_path: Path) -> None:
    store = await _store(tmp_path)
    try:
        collection = _Collection(["history-a", "history-b"])
        store._chroma_collection = collection

        await store._commit_and_prune("invented summary", ["history-a", "history-b"])

        assert collection.calls == ["add", "delete"]
        assert [i for i in collection.ids if i.startswith("macro-")]
        assert not collection.ids & {"history-a", "history-b"}
    finally:
        await store.close()


async def test_a_failing_delete_keeps_the_summary_and_does_not_propagate(tmp_path: Path) -> None:
    store = await _store(tmp_path)
    try:
        collection = _Collection(["history-a", "history-b"], fail_on="delete")
        store._chroma_collection = collection

        await store._commit_and_prune("invented summary", ["history-a", "history-b"])

        assert [i for i in collection.ids if i.startswith("macro-")]
        assert {"history-a", "history-b"} <= collection.ids
        assert "MACRO_LEARNING" in await _history_inputs(store)
    finally:
        await store.close()


async def test_a_failing_add_leaves_the_old_embeddings_and_sqlite_as_committed(tmp_path: Path) -> None:
    store = await _store(tmp_path)
    try:
        collection = _Collection(["history-a"], fail_on="add")
        store._chroma_collection = collection

        await store._commit_and_prune("invented summary", ["history-a"])

        assert collection.calls == ["add"]
        assert collection.ids == {"history-a"}
        assert "MACRO_LEARNING" in await _history_inputs(store)
    finally:
        await store.close()
