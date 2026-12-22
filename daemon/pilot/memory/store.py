"""Memory store — SQLite for action history, ChromaDB for semantic search.

Memory updates are asynchronous and never block the main execution pipeline.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiofiles.os

from pilot.config import DATA_DIR, DB_FILE
from pilot.db.sqlite_pool import AsyncSqlitePool
from pilot.intelligence.experience import (
    PrivacyClass,
    get_experience_context,
)
from pilot.memory.assembler import DUPLICATE_SIMILARITY, TemporalContextAssembler, memory_terms, term_similarity
from pilot.memory.sliding_window import get_token_count
from pilot.memory.temporal import (
    MemoryProvenance,
    MemoryScope,
    TemporalFact,
    TemporalMemoryStore,
)
from pilot.models.router import ModelRouter
from pilot.task_request import readable_request

PROFILE_TOKENS = 400  # what the person told Heliox about themselves, at most, in every context
PROFILE_RANK_BY_QUERY = True  # over budget, keep the profile lines that match the request (pilot.memory.tune)

if TYPE_CHECKING:
    from pilot.actions import ActionPlan, ActionResult

logger = logging.getLogger("pilot.memory.store")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS action_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    session_id TEXT NOT NULL DEFAULT 'default',
    user_input TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    results_json TEXT,
    success INTEGER DEFAULT 1,
    explanation TEXT DEFAULT ''
);

-- Where each session's current conversation begins: the planner reads only the turns after it.
CREATE TABLE IF NOT EXISTS conversation_starts (
    session_id TEXT PRIMARY KEY,
    after_id INTEGER NOT NULL,
    started_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_preferences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT UNIQUE NOT NULL,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_history_timestamp ON action_history(timestamp);
CREATE INDEX IF NOT EXISTS idx_history_success ON action_history(success);
CREATE INDEX IF NOT EXISTS idx_prefs_key ON user_preferences(key);
"""


def _cpu_embedding_function() -> Any:
    """Chroma's default embedding model, pinned to the CPU.

    Left alone, Chroma runs it on every ONNX Runtime provider it finds, so with onnxruntime-gpu installed it would
    open a CUDA context inside the daemon process, where a GPU fault or reset could take the daemon down. The
    model is small (all-MiniLM-L6-v2); the CPU is fast enough. None (Chroma's own default) when it cannot be built.
    """
    try:
        from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2

        return ONNXMiniLM_L6_V2(preferred_providers=["CPUExecutionProvider"])
    except Exception:
        return None


class MemoryStore:
    """Persistent memory with action history and semantic preference learning."""

    def __init__(
        self,
        checkpoint_interval_seconds: int = 300,
        pruning_interval_seconds: int = 3600,
        pruning_min_memories: int = 10,
        temporal_db_file: str | Path | None = None,
        *,
        db_file: str | Path | None = None,
        semantic_search: bool = True,
        consolidation_interval_seconds: int = 6 * 3600,
    ) -> None:
        # db_file and semantic_search=False let a benchmark or test run the real store in a folder of its own,
        # without the vector index (pilot.memory.bench).
        self._db_file_override = Path(db_file) if db_file else None
        self._consolidation_interval = consolidation_interval_seconds
        self._consolidation_task: asyncio.Task[None] | None = None
        self.last_consolidation: dict[str, Any] = {}
        self._semantic_search = semantic_search
        # What the person told Heliox about themselves (UserProfile.context_lines): always in the context.
        self._profile_source: Any = None
        # relation -> name from the profile ("manager" -> "Rahul"): followed when a request names the relation.
        self._people_source: Any = None
        self._pool: AsyncSqlitePool | None = None
        self._chroma_collection: Any = None
        self._workspace_index = None
        self._temporal: TemporalMemoryStore | None = None
        self._context_assembler: TemporalContextAssembler | None = None
        self._temporal_db_file = Path(temporal_db_file) if temporal_db_file else None

        self._checkpoint_task: asyncio.Task[None] | None = None
        self._checkpoint_interval_seconds = checkpoint_interval_seconds

        self._pruning_task: asyncio.Task[None] | None = None
        self._pruning_interval_seconds = pruning_interval_seconds
        self._pruning_min_memories = pruning_min_memories

    async def initialize(self, router: ModelRouter = None) -> None:
        # Resolved here, not in __init__, so the defaults follow pilot.config at start-up.
        self._db_file = self._db_file_override or Path(DB_FILE)
        self._data_dir = self._db_file_override.parent if self._db_file_override else Path(DATA_DIR)
        await aiofiles.os.makedirs(self._data_dir, exist_ok=True)

        self._pool = AsyncSqlitePool(self._db_file)
        await self._pool.start()

        async with self._pool.write() as db:
            await db.executescript(SCHEMA_SQL)
            cursor = await db.execute("PRAGMA table_info(action_history)")
            columns = {row[1] for row in await cursor.fetchall()}
            await cursor.close()
            if "session_id" not in columns:
                await db.execute("ALTER TABLE action_history ADD COLUMN session_id TEXT NOT NULL DEFAULT 'default'")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_history_session ON action_history(session_id, id)")
            await db.commit()

        temporal_path = self._temporal_db_file or self._db_file.with_name("temporal_memory.db")
        self._temporal = TemporalMemoryStore(temporal_path)
        await self._temporal.initialize()
        self._context_assembler = TemporalContextAssembler(self._temporal)

        if self._semantic_search:
            await asyncio.to_thread(self._init_chroma)
            self._init_workspace_index()

        if self._checkpoint_interval_seconds > 0:
            self._checkpoint_task = asyncio.create_task(self._periodic_checkpoint_loop())
            logger.info(
                "Memory WAL checkpoint scheduler started (interval=%ss)",
                self._checkpoint_interval_seconds,
            )

        if self._consolidation_interval > 0 and self._checkpoint_interval_seconds > 0:
            self._consolidation_task = asyncio.create_task(self._consolidation_loop())

        if router and self._pruning_interval_seconds > 0:
            self._pruning_task = asyncio.create_task(self._periodic_pruning_loop(router))
            logger.info("Semantic memory pruning scheduler started.")

    def _init_workspace_index(self) -> None:
        """Initialize the workspace RAG index."""
        from pilot.memory.workspace_index import WorkspaceIndex

        workspace_dir = self._data_dir / "workspace_index"
        self._workspace_index = WorkspaceIndex(workspace_dir)

        logger.info("WorkspaceIndex initialized at %s", workspace_dir)

    def _init_chroma(self) -> None:
        """Initialize ChromaDB for semantic search (best-effort)."""
        try:
            import chromadb

            chroma_dir = self._data_dir / "chroma"
            chroma_dir.mkdir(parents=True, exist_ok=True)

            client = chromadb.PersistentClient(path=str(chroma_dir))

            self._chroma_collection = client.get_or_create_collection(
                name="pilot_memory",
                metadata={"hnsw:space": "cosine"},
                embedding_function=_cpu_embedding_function(),
            )

            logger.info("ChromaDB initialized at %s", chroma_dir)

        except ImportError:
            logger.warning("ChromaDB not available — semantic memory disabled")

        except Exception:
            logger.exception("ChromaDB initialization failed")

    async def checkpoint(self) -> dict[str, Any]:
        """Trigger a manual SQLite WAL checkpoint."""
        if not self._pool:
            return {"status": "error", "message": "Memory store is not initialized"}

        result = await self._pool.checkpoint()

        logger.info("Memory WAL checkpoint completed: %s", result)
        return {"status": "ok", **result}

    async def _periodic_checkpoint_loop(self) -> None:
        """Periodically checkpoint SQLite WAL data."""
        while True:
            await asyncio.sleep(self._checkpoint_interval_seconds)

            try:
                await self.checkpoint()

            except asyncio.CancelledError:
                raise

            except Exception:
                logger.exception("Periodic memory WAL checkpoint failed")

    async def _periodic_pruning_loop(self, router: ModelRouter) -> None:
        """Periodically cluster and prune semantic memory."""
        while True:
            await asyncio.sleep(self._pruning_interval_seconds)

            try:
                logger.info("Starting background semantic memory pruning...")
                await self._cluster_and_prune(router)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Background semantic memory pruning failed")

    async def _cluster_and_prune(self, router: ModelRouter) -> None:
        """Background task to cluster semantic memories and prune redundancies."""
        try:
            import numpy as np
            from sklearn.cluster import DBSCAN
        except ImportError:
            logger.warning("Optional dependencies 'numpy' or 'scikit-learn' missing. Semantic pruning disabled.")
            return

        """Identify semantic clusters in ChromaDB, summarize, and prune SQLite/Chroma."""
        if self._chroma_collection is None or not self._pool:
            return

        # 1. Fetch unsummarized memories from ChromaDB
        # We assume we add a metadata flag like "is_macro: false" to raw logs
        chroma_data = await asyncio.to_thread(
            self._chroma_collection.get,
            where={"is_macro": {"$ne": True}},  # Fetch granular logs only
            include=["embeddings", "documents", "metadatas"],
        )

        if not chroma_data["documents"] or len(chroma_data["documents"]) < self._pruning_min_memories:
            logger.debug("Not enough granular memories to justify pruning.")
            return

        embeddings = chroma_data["embeddings"]
        documents = chroma_data["documents"]
        ids = chroma_data["ids"]

        # 2. Apply Clustering (e.g., DBSCAN via scikit-learn)
        X = np.array(embeddings)
        # eps defines the semantic proximity threshold
        clustering = DBSCAN(eps=0.3, min_samples=3, metric="cosine").fit(X)

        # 3. Process each cluster
        clusters = set(clustering.labels_)
        for cluster_id in clusters:
            if cluster_id == -1:
                continue  # Skip noise/unclustered items

            # Gather the memories belonging to this cluster
            cluster_indices = np.where(clustering.labels_ == cluster_id)[0]
            cluster_docs = [documents[i] for i in cluster_indices]
            cluster_ids = [ids[i] for i in cluster_indices]

            # Extract SQLite IDs from the Chroma IDs (assuming format "history-{id}")
            # Ensure safe parsing based on how they format IDs

            # 4. Synthesize the Macro-Learning using the ModelRouter
            # We construct a prompt asking the LLM to summarize the patterns
            synthesis_prompt = (
                "Identify the core user preference or workflow pattern from "
                "these related historical actions:\n" + "\n".join(cluster_docs)
            )

            # Pass to the local LLM router
            macro_summary = await router.generate(prompt=synthesis_prompt)

            # 5. Commit Macro-Node & Prune Granular Logs
            await self._commit_and_prune(macro_summary, cluster_ids)

    async def _commit_and_prune(self, macro_summary: str, old_chroma_ids: list[str]) -> None:
        """Insert the new macro-learning and delete the granular logs."""
        now = datetime.now(UTC).isoformat()
        macro_id_str = f"macro-{now}"

        # A. Update SQLite
        async with self._pool.write() as db:
            # 1. Insert the new macro summary as a high-level plan
            await db.execute(
                """INSERT INTO action_history
                   (timestamp, user_input, plan_json, results_json, success, explanation)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (now, "MACRO_LEARNING", "{}", "[]", 1, macro_summary),
            )

            # 2. Prune old records (Extracting SQLite timestamps/IDs from old_chroma_ids)
            # You will need to parse the timestamp out of the 'history-{timestamp}' string
            for c_id in old_chroma_ids:
                ts = c_id.replace("history-", "")
                await db.execute("DELETE FROM action_history WHERE timestamp = ?", (ts,))

            await db.commit()

        # B. Update ChromaDB: the macro embedding goes in before the granular ones are deleted, so a
        # vector-store failure part way leaves extra embeddings, never none. SQLite stays as committed.
        if self._chroma_collection is not None:
            try:
                await asyncio.to_thread(
                    self._chroma_collection.add,
                    documents=[macro_summary],
                    metadatas=[{"timestamp": now, "is_macro": True}],
                    ids=[macro_id_str],
                )
                await asyncio.to_thread(self._chroma_collection.delete, ids=old_chroma_ids)
            except Exception:
                logger.warning(
                    "Memory pruning: the vector store update failed; %d granular embeddings may remain",
                    len(old_chroma_ids),
                    exc_info=True,
                )

    async def record_note(self, user_input: str, explanation: str, *, session_id: str = "default") -> None:
        """One activity-log line that ran nothing (e.g. an interrupted task the person chose to leave): shown in
        the activity log as not successful, never used as an example of what worked."""
        if not self._pool:
            return
        async with self._pool.write() as db:
            await db.execute(
                """INSERT INTO action_history
                   (timestamp, session_id, user_input, plan_json, results_json, success, explanation)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (datetime.now(UTC).isoformat(), session_id, user_input, "{}", "[]", 0, explanation),
            )
            await db.commit()

    async def record(
        self,
        user_input: str,
        plan: ActionPlan,
        results: list[ActionResult],
        *,
        session_id: str = "default",
        task_id: str = "",
        provenance_event_id: str = "",
        verification: Any | None = None,
        task_complete: bool = True,
    ) -> None:
        """Record execution results; temporal success requires task completion and a passing verifier."""
        if not self._pool:
            return

        now = datetime.now(UTC).isoformat()
        plan_json = plan.model_dump_json()

        results_json = json.dumps([r.model_dump() for r in results])

        success = all(r.success for r in results)

        async with self._pool.write() as db:
            await db.execute(
                """INSERT INTO action_history
                   (timestamp, session_id, user_input, plan_json, results_json, success, explanation)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    now,
                    session_id,
                    user_input,
                    plan_json,
                    results_json,
                    int(success),
                    plan.explanation,
                ),
            )

            await db.commit()

        if self._chroma_collection is not None:
            try:
                await asyncio.to_thread(
                    self._chroma_collection.add,
                    documents=[user_input],
                    metadatas=[
                        {
                            "timestamp": now,
                            "session_id": session_id,
                            "success": str(success),
                            "explanation": plan.explanation[:500],
                        }
                    ],
                    ids=[f"history-{now}"],
                )

            except Exception:
                logger.debug("ChromaDB write failed", exc_info=True)

        if self._temporal is not None and not getattr(plan, "actions", None):
            answer = str(getattr(plan, "explanation", "") or "").strip()
            if answer and not getattr(plan, "error", None):
                # An answer is worth remembering too ("the Q4 summary for Lisbon: revenue up 12 percent"), even
                # where there is no vector index to find it in the history later.
                await self._temporal.record_episode(
                    session_id=session_id or get_experience_context().session_id or "default",
                    task_id=task_id or get_experience_context().task_id,
                    summary=f"Request: {user_input[:500]}. Answer: {answer[:500]}",
                    outcome="answered",
                    tags=["conversation"],
                    importance=0.45,
                    provenance_event_id=provenance_event_id,
                )
        if self._temporal is not None and getattr(plan, "actions", None):
            context = get_experience_context()
            effective_session_id = session_id or context.session_id or "default"
            effective_task_id = task_id or context.task_id
            verified = (
                bool(results)
                and bool(getattr(plan, "actions", None))
                and success
                and task_complete
                and verification is not None
                and bool(getattr(verification, "passed", False))
            )
            verification_failed = verification is not None and not bool(getattr(verification, "passed", False))
            outcome = (
                "success"
                if verified
                else "failure"
                if not success or verification_failed
                else "in_progress"
                if task_complete is False and verification is not None
                else "unverified"
            )
            action_types = sorted(
                {
                    str(getattr(getattr(action, "action_type", ""), "value", ""))
                    for action in getattr(plan, "actions", [])
                    if getattr(getattr(action, "action_type", ""), "value", "")
                }
            )
            result_summaries = [
                {
                    "success": bool(getattr(result, "success", False)),
                    "error": str(getattr(result, "error", "") or "")[:300],
                }
                for result in results
            ]
            await self._temporal.record_episode(
                session_id=effective_session_id,
                task_id=effective_task_id,
                summary=(f"Request: {user_input[:500]}. Plan: {str(getattr(plan, 'explanation', ''))[:500]}"),
                outcome=outcome,
                tags=action_types,
                importance=0.65 if success else 0.8,
                provenance_event_id=provenance_event_id,
                payload={
                    "results": result_summaries,
                    "verification_passed": bool(getattr(verification, "passed", False)),
                },
                provenance=(MemoryProvenance.VERIFIED_OUTCOME if verified else MemoryProvenance.INFERRED),
            )

    async def record_task_completion(
        self,
        goal: str,
        *,
        session_id: str,
        task_id: str,
        action_types: list[str] | None = None,
        independently_verified: bool = False,
    ) -> None:
        """Store a completion claim, promoting it only when deterministic evidence verifies it."""
        if self._temporal is None:
            return
        context = get_experience_context()
        await self._temporal.record_episode(
            session_id=session_id or context.session_id or "default",
            task_id=task_id or context.task_id,
            summary=(
                f"Verified task completion: {goal[:500]}"
                if independently_verified
                else f"Completion claim: {goal[:500]}"
            ),
            outcome="success" if independently_verified else "unverified",
            tags=action_types or [],
            importance=0.75,
            payload={
                "verification_passed": independently_verified,
                "completion_basis": (
                    "exact_editable_text_match" if independently_verified else "model_claim_cites_fresh_observation"
                ),
            },
            provenance=(
                MemoryProvenance.VERIFIED_OUTCOME if independently_verified else MemoryProvenance.MODEL_SYNTHESIS
            ),
        )

    def set_profile_source(self, source: Any) -> None:
        """``source()`` returns the lines the person told Heliox about themselves; they lead every context."""
        self._profile_source = source

    def set_people_source(self, source: Any) -> None:
        """``source()`` returns relation -> name; a request naming the relation also searches for the name."""
        self._people_source = source

    def _profile_block(self, budget: int, query: str = "") -> str:
        if self._profile_source is None or budget <= 0:
            return ""
        try:
            lines = [str(line) for line in self._profile_source() if str(line).strip()]
        except Exception:
            logger.debug("Could not read the profile for context", exc_info=True)
            return ""
        header = "What they have told Heliox about themselves:"
        if get_token_count("\n".join([header, *(f"- {line}" for line in lines)])) > budget:
            # More than fits: the lines that share words with the request first, then the most recent ones.
            wanted = memory_terms(query)
            order = sorted(
                range(len(lines)),
                key=lambda i: (len(wanted & memory_terms(lines[i])) * (1 if PROFILE_RANK_BY_QUERY else 0), i),
                reverse=True,
            )
        else:
            order = list(range(len(lines)))
        kept: list[int] = []
        for i in order:
            trial = sorted([*kept, i])
            if get_token_count("\n".join([header, *(f"- {lines[j]}" for j in trial)])) <= budget:
                kept = trial
        return "\n".join([header, *(f"- {lines[i]}" for i in kept)]) if kept else ""

    async def get_context(
        self,
        query: str,
        n_results: int = 5,
        *,
        session_id: str | None = None,
        task_id: str | None = None,
        max_tokens: int = 2000,
    ) -> str:
        """Retrieve ranked memory context without exceeding the token budget."""
        parts: list[str] = []
        max_tokens = max(0, int(max_tokens))
        if self._people_source is not None:
            from pilot.memory.links import expand_query

            try:
                query = expand_query(query, self._people_source())  # "my manager" also searches for "Rahul"
            except Exception:
                logger.debug("Could not follow people links", exc_info=True)
        about = self._profile_block(min(PROFILE_TOKENS, max_tokens // 2), query)
        if about:
            parts.append(about)
            max_tokens -= get_token_count(about)
        context = get_experience_context()
        effective_session_id = session_id or context.session_id or "default"
        effective_task_id = task_id if task_id is not None else context.task_id

        seen_terms: list[frozenset[str]] = []
        if self._context_assembler is not None:
            assembled = await self._context_assembler.assemble(
                query,
                session_id=effective_session_id,
                task_id=effective_task_id,
                max_tokens=max_tokens,
                skip_fact_prefixes=("user profile:",) if about else (),
            )
            if assembled.text:
                parts.append(assembled.text)
            seen_terms.extend(memory_terms(item.text) for item in assembled.items)

        def _append_if_fits(line: str) -> bool:
            candidate = "\n".join([*parts, line])
            if get_token_count(candidate) > max_tokens:
                return False
            parts.append(line)
            return True

        if self._chroma_collection is not None:
            try:
                # Fetch extra so dropping repeats still leaves n_results distinct episodes.
                query_args: dict[str, Any] = {
                    "query_texts": [query],
                    "n_results": n_results * 3,
                }
                if session_id is not None:
                    query_args["where"] = {"session_id": effective_session_id}
                results = await asyncio.to_thread(self._chroma_collection.query, **query_args)

                if results["documents"] and results["documents"][0]:
                    distances = (results.get("distances") or [[]])[0] or []
                    ranked = []
                    for index, (doc, meta) in enumerate(
                        zip(results["documents"][0], results["metadatas"][0], strict=False)
                    ):
                        meta = meta if isinstance(meta, dict) else {}
                        if meta.get("source") == "verified_reflection":
                            continue
                        distance = float(distances[index]) if index < len(distances) else float(index)
                        score = self._legacy_recency(meta.get("timestamp")) / (1.0 + max(0.0, distance))
                        ranked.append((score, -index, doc, meta))
                    added = 0
                    for _score, _order, doc, meta in sorted(ranked, key=lambda entry: entry[:2], reverse=True):
                        if added >= n_results:
                            break
                        terms = memory_terms(str(doc))
                        if any(term_similarity(terms, seen) >= DUPLICATE_SIMILARITY for seen in seen_terms):
                            continue
                        if _append_if_fits(
                            "- [legacy episode; source=semantic history] "
                            f'"{doc}" (result: {meta.get("explanation", "N/A")})'
                        ):
                            seen_terms.append(terms)
                            added += 1

            except Exception:
                logger.debug("ChromaDB query failed", exc_info=True)

        if self._pool:
            prefs = await self._get_preferences()

            if prefs:
                for k, v in prefs.items():
                    _append_if_fits(f"- [legacy preference; source=stored setting] {k}: {v}")

        return "\n".join(parts) if parts else ""

    @staticmethod
    def _legacy_recency(timestamp: object, now: datetime | None = None) -> float:
        """Same age weighting as temporal episodes: about a 21-day decay toward a 0.25 floor."""
        try:
            recorded = datetime.fromisoformat(str(timestamp))
        except ValueError:
            return 0.25
        if recorded.tzinfo is None:
            recorded = recorded.replace(tzinfo=UTC)
        age_days = max(0.0, ((now or datetime.now(UTC)) - recorded).total_seconds() / 86400)
        return 0.25 + 0.75 * math.exp(-age_days / 21.0)

    async def record_verified_reflection(
        self,
        lesson: str,
        *,
        outcome: str,
        session_id: str,
        occurred_at: str,
    ) -> bool:
        """Index a distilled verifier-backed lesson for semantic case retrieval."""
        if (
            self._chroma_collection is None
            or not isinstance(lesson, str)
            or not lesson.strip()
            or outcome not in {"passed", "failed"}
        ):
            return False
        memory_id = hashlib.sha256(f"{session_id}\0{occurred_at}\0{outcome}\0{lesson}".encode()).hexdigest()
        await asyncio.to_thread(
            self._chroma_collection.upsert,
            documents=[lesson],
            metadatas=[
                {
                    "source": "verified_reflection",
                    "outcome": outcome,
                    "success": str(outcome == "passed"),
                    "session_id": session_id or "default",
                    "timestamp": occurred_at,
                }
            ],
            ids=[f"reflection-{memory_id}"],
        )
        return True

    async def search_verified_reflections(self, query: str, *, limit: int = 3) -> list[dict[str, str]]:
        """Search only distilled, verifier-backed cases in the semantic memory index."""
        if self._chroma_collection is None or not query.strip():
            return []
        bounded_limit = max(1, min(int(limit), 10))
        try:
            results = await asyncio.to_thread(
                self._chroma_collection.query,
                query_texts=[query],
                n_results=bounded_limit,
                where={"source": "verified_reflection"},
            )
        except Exception:
            logger.debug("Verified reflection search failed", exc_info=True)
            return []
        documents = results.get("documents") or [[]]
        metadatas = results.get("metadatas") or [[]]
        documents = documents[0] if documents and isinstance(documents[0], list) else []
        metadatas = metadatas[0] if metadatas and isinstance(metadatas[0], list) else []
        found: list[dict[str, str]] = []
        for document, metadata in zip(documents, metadatas, strict=False):
            if not isinstance(document, str) or not document.strip():
                continue
            if not isinstance(metadata, dict):
                continue
            if metadata.get("source") != "verified_reflection":
                continue
            outcome = metadata.get("outcome", "")
            if outcome not in {"passed", "failed"}:
                continue
            found.append({"lesson": document, "outcome": outcome})
        return found

    async def start_conversation(self, session_id: str) -> int:
        """Begin a fresh conversation for ``session_id``: the planner stops reading the turns before it.

        Nothing is deleted; the earlier turns stay in the history view and in search. Returns how many
        earlier turns of that session the planner will no longer see.
        """
        if not self._pool:
            return 0
        async with self._pool.write() as db:
            cursor = await db.execute("SELECT COALESCE(MAX(id), 0) FROM action_history")
            after_id = int((await cursor.fetchone())[0])
            await cursor.close()
            cursor = await db.execute(
                """SELECT COUNT(*) FROM action_history WHERE session_id = ? AND id > COALESCE(
                       (SELECT after_id FROM conversation_starts WHERE session_id = ?), 0)""",
                (session_id, session_id),
            )
            hidden = int((await cursor.fetchone())[0])
            await cursor.close()
            await db.execute(
                """INSERT INTO conversation_starts (session_id, after_id, started_at) VALUES (?, ?, ?)
                   ON CONFLICT(session_id) DO UPDATE SET after_id = excluded.after_id,
                   started_at = excluded.started_at""",
                (session_id, after_id, datetime.now(UTC).isoformat()),
            )
            await db.commit()
        return hidden

    async def get_history(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        session_id: str | None = None,
        current_conversation: bool = False,
    ) -> list[dict[str, Any]]:
        """Recent turns, newest first. ``current_conversation`` leaves out a session's turns from before its
        latest :meth:`start_conversation`."""
        if not self._pool:
            return []

        async with self._pool.read() as db:
            if session_id is not None and current_conversation:
                cursor = await db.execute(
                    """SELECT id, timestamp, user_input, success, explanation
                       FROM action_history
                       WHERE session_id = ? AND id > COALESCE(
                           (SELECT after_id FROM conversation_starts WHERE session_id = ?), 0)
                       ORDER BY id DESC
                       LIMIT ?
                       OFFSET ?""",
                    (session_id, session_id, limit, offset),
                )
            elif session_id is None:
                cursor = await db.execute(
                    """SELECT id, timestamp, user_input, success, explanation
                       FROM action_history
                       ORDER BY id DESC
                       LIMIT ?
                       OFFSET ?""",
                    (limit, offset),
                )
            else:
                cursor = await db.execute(
                    """SELECT id, timestamp, user_input, success, explanation
                       FROM action_history
                       WHERE session_id = ?
                       ORDER BY id DESC
                       LIMIT ?
                       OFFSET ?""",
                    (session_id, limit, offset),
                )

            rows = await cursor.fetchall()

            await cursor.close()

        return [
            {
                "id": r[0],
                "timestamp": r[1],
                # Entries written before the request split hold the planner's revision prompt; show the
                # person's words and corrections instead (the stored row is not rewritten).
                "user_input": readable_request(r[2]),
                "success": bool(r[3]),
                "explanation": r[4],
            }
            for r in rows
        ]

    async def set_preference(
        self,
        key: str,
        value: str,
        *,
        provenance: MemoryProvenance = MemoryProvenance.SYSTEM_OBSERVATION,
        confidence: float = 0.75,
        event_id: str = "",
    ) -> None:
        if not self._pool:
            return

        now = datetime.now(UTC).isoformat()

        async with self._pool.write() as db:
            await db.execute(
                """INSERT INTO user_preferences (key, value, updated_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(key)
                   DO UPDATE SET
                       value=excluded.value,
                       updated_at=excluded.updated_at""",
                (key, value, now),
            )

            await db.commit()

        if self._temporal is not None:
            await self._temporal.remember_fact(
                subject="user",
                predicate=f"preference:{key}",
                value=value,
                scope=MemoryScope.USER,
                confidence=confidence,
                provenance=provenance,
                event_id=event_id,
                privacy_class=PrivacyClass.SENSITIVE,
            )

    async def remember_fact(self, **kwargs: Any) -> TemporalFact | None:
        """Store a provenance-labelled temporal fact when temporal memory is active."""
        if self._temporal is None:
            return None
        return await self._temporal.remember_fact(**kwargs)

    async def put_working(
        self,
        *,
        session_id: str,
        task_id: str,
        key: str,
        value: Any,
        priority: float = 0.5,
        ttl_seconds: float = 3600,
    ) -> None:
        """Upsert short-lived task state for bounded planner context."""
        if self._temporal is None:
            return
        await self._temporal.put_working(
            session_id=session_id,
            task_id=task_id,
            key=key,
            value=value,
            priority=priority,
            ttl_seconds=ttl_seconds,
        )

    async def clear_task_working(self, *, session_id: str, task_id: str) -> int:
        """Forget completed task state while keeping its verified episode."""
        if self._temporal is None:
            return 0
        return await self._temporal.clear_task_working(
            session_id=session_id,
            task_id=task_id,
        )

    async def temporal_status(self, *, limit: int = 50) -> dict[str, Any]:
        """Return reviewable facts and counts for the local memory controls."""
        if self._temporal is None:
            return {
                "available": False,
                "facts": [],
                "counts": {
                    "facts": {},
                    "episodes": 0,
                    "working_items": 0,
                },
            }
        facts = await self._temporal.list_facts(limit=limit)
        counts = await self._temporal.stats()
        return {
            "available": True,
            "facts": [
                {
                    "fact_id": fact.fact_id,
                    "subject": fact.subject,
                    "predicate": fact.predicate,
                    "value": fact.value,
                    "scope": fact.scope.value,
                    "status": fact.status.value,
                    "confidence": fact.confidence,
                    "provenance": fact.provenance.value,
                    "evidence_count": fact.evidence_count,
                    "valid_from": fact.valid_from,
                    "valid_until": fact.valid_until,
                    "updated_at": fact.updated_at,
                }
                for fact in facts
            ],
            "counts": counts,
        }

    async def retract_fact(self, fact_id: str, *, reason: str = "") -> TemporalFact:
        """Retract one learned fact at the user's request."""
        if self._temporal is None:
            raise RuntimeError("Temporal memory is not initialized")
        return await self._temporal.retract_fact(fact_id, reason=reason)

    async def erase_fact(self, fact_id: str, *, reason: str = "") -> None:
        """Forget one fact for good: retracted, and its stored words overwritten (see TemporalMemoryStore)."""
        if self._temporal is None:
            raise RuntimeError("Temporal memory is not initialized")
        await self._temporal.erase_fact(fact_id, reason=reason)

    async def get_preference(self, key: str) -> str | None:
        """Return the stored value for *key*, or None if not found."""
        if not self._pool:
            return None

        async with self._pool.read() as db:
            cursor = await db.execute("SELECT value FROM user_preferences WHERE key = ?", (key,))
            row = await cursor.fetchone()
            await cursor.close()

        return row[0] if row else None

    async def _get_preferences(self) -> dict[str, str]:
        if not self._pool:
            return {}

        async with self._pool.read() as db:
            cursor = await db.execute("SELECT key, value FROM user_preferences")

            rows = await cursor.fetchall()

            await cursor.close()

        return {r[0]: r[1] for r in rows}

    async def index_workspace(self, folder_path: str) -> dict:
        """Index a workspace folder for semantic search."""
        if self._workspace_index is None:
            return {
                "success": False,
                "error": "Workspace index not initialized",
            }

        return await asyncio.to_thread(
            self._workspace_index.index_workspace,
            folder_path,
        )

    async def search_workspace(
        self,
        query: str,
        n_results: int = 5,
    ) -> list:
        """Search the workspace index semantically."""
        if self._workspace_index is None:
            return []

        return await asyncio.to_thread(
            self._workspace_index.search,
            query,
            n_results,
        )

    async def consolidate(self) -> dict[str, int]:
        """One upkeep pass over long-term memory (pilot.memory.consolidate)."""
        from pilot.memory.consolidate import consolidate

        if self._temporal is None:
            return {}
        report = await consolidate(self._temporal)
        self.last_consolidation = {**report, "at": datetime.now(UTC).isoformat()}
        return report

    async def _consolidation_loop(self) -> None:
        await asyncio.sleep(120)  # let start-up finish first
        while True:
            try:
                await self.consolidate()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("Memory consolidation failed", exc_info=True)
            await asyncio.sleep(self._consolidation_interval)

    async def counts(self) -> dict[str, int]:
        """How much is kept: conversation turns, and long-term facts plus episodes."""
        found = {"history": 0, "long_term": 0}
        if self._pool is not None:
            async with self._pool.read() as db:
                cursor = await db.execute("SELECT COUNT(*) FROM action_history")
                found["history"] = int((await cursor.fetchone())[0])
                await cursor.close()
        if self._temporal is not None:
            temporal = await self._temporal.counts()
            found["long_term"] = temporal["temporal_facts"] + temporal["episodic_memories"]
        return found

    async def clear_history(self) -> int:
        """Delete every remembered request and answer, and the copies kept for semantic search."""
        removed = (await self.counts())["history"]
        if self._pool is not None:
            async with self._pool.write() as db:
                await db.execute("DELETE FROM action_history")
                await db.execute("DELETE FROM user_preferences")
                await db.commit()
        if self._chroma_collection is not None:
            try:
                ids = self._chroma_collection.get().get("ids") or []
                if ids:
                    self._chroma_collection.delete(ids=ids)
            except Exception:
                logger.warning("Could not clear the semantic search copies", exc_info=True)
        return removed

    async def clear_long_term(self) -> int:
        """Delete every long-term fact, episode and piece of working memory."""
        return await self._temporal.clear() if self._temporal is not None else 0

    async def close(self) -> None:
        if self._consolidation_task is not None:
            self._consolidation_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._consolidation_task
            self._consolidation_task = None
        if self._checkpoint_task:
            self._checkpoint_task.cancel()

            with contextlib.suppress(asyncio.CancelledError):
                await self._checkpoint_task

            self._checkpoint_task = None

        if self._pool:
            # Final checkpoint before shutdown
            await self.checkpoint()

            await self._pool.close()

            self._pool = None

        if self._temporal is not None:
            await self._temporal.close()
            self._temporal = None
            self._context_assembler = None

        if self._pruning_task:
            self._pruning_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._pruning_task
            self._pruning_task = None
