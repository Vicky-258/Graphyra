"""Persistent SQLite backend for Graphyra-Core KnowledgeStore contracts."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Tuple

if TYPE_CHECKING:
    from graphyra_core.extraction.base import ExtractionResult
from graphyra_core.knowledge.assertions import (
    Assertion,
    AssertionPolarity,
    AssertionStatus,
    EvidenceSpan,
)
from graphyra_core.knowledge.entities import Entity
from graphyra_core.knowledge.relationships import Directionality, Relationship
from graphyra_core.knowledge.resolution import EntityMention
from graphyra_core.knowledge.store import KnowledgeStore
from graphyra_core.knowledge.validation import (
    KnowledgeValidationError,
    validate_assertion,
    validate_entity,
    validate_evidence_span,
    validate_relationship,
)

KNOWLEDGE_SCHEMA_VERSION = "1.0"


class DuplicateRecordError(KnowledgeValidationError):
    """Raised when attempting to insert a record whose primary ID already exists."""


class UnsupportedKnowledgeSchemaError(ValueError):
    """Raised when opening a SQLite knowledge database with an unsupported schema version."""


def _dumps_canonical(mapping: Mapping[str, Any]) -> str:
    return json.dumps(
        {k: mapping[k] for k in sorted(mapping.keys())},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _loads_dict(raw: Optional[str]) -> Dict[str, Any]:
    if not raw:
        return {}
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, dict) else {}


class SQLiteKnowledgeStore(KnowledgeStore):
    """
    Persistent, transactional SQLite implementation of KnowledgeStore.
    Enforces foreign keys, deterministic JSON serialization, schema versioning, and strict duplicate rejection.
    """

    def __init__(self, db_path: str | os.PathLike[str]) -> None:
        self.db_path = Path(db_path)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._initialize_or_verify_schema()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None  # type: ignore[assignment]

    def __enter__(self) -> "SQLiteKnowledgeStore":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def _ensure_open(self) -> sqlite3.Connection:
        if self._conn is None:
            raise sqlite3.ProgrammingError("SQLiteKnowledgeStore connection is closed.")
        return self._conn

    def _initialize_or_verify_schema(self) -> None:
        conn = self._ensure_open()
        has_meta = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_metadata'"
        ).fetchone()
        if has_meta:
            row = conn.execute(
                "SELECT value FROM schema_metadata WHERE key = 'schema_version'"
            ).fetchone()
            ver = row[0] if row else None
            if ver != KNOWLEDGE_SCHEMA_VERSION:
                self.close()
                raise UnsupportedKnowledgeSchemaError(
                    f"Unsupported knowledge schema_version {ver!r}; expected {KNOWLEDGE_SCHEMA_VERSION!r}."
                )
            return

        with conn:
            conn.executescript(
                """
                CREATE TABLE schema_metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE entities (
                    id TEXT PRIMARY KEY,
                    canonical_name TEXT NOT NULL,
                    entity_type TEXT NOT NULL,
                    metadata_json TEXT NOT NULL
                );
                CREATE TABLE entity_aliases (
                    entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
                    alias TEXT NOT NULL,
                    PRIMARY KEY (entity_id, alias)
                );
                CREATE TABLE mentions (
                    id TEXT PRIMARY KEY,
                    surface_text TEXT NOT NULL,
                    entity_type_hint TEXT,
                    document_id TEXT NOT NULL,
                    section_id TEXT NOT NULL,
                    block_id TEXT NOT NULL,
                    chunk_id TEXT,
                    start_offset INTEGER NOT NULL CHECK(start_offset >= 0),
                    end_offset INTEGER NOT NULL CHECK(end_offset > start_offset),
                    quoted_text TEXT NOT NULL,
                    offset_unit TEXT NOT NULL,
                    metadata_json TEXT NOT NULL
                );
                CREATE TABLE assertions (
                    id TEXT PRIMARY KEY,
                    subject_id TEXT NOT NULL REFERENCES entities(id),
                    predicate TEXT NOT NULL,
                    object_id TEXT NOT NULL REFERENCES entities(id),
                    polarity TEXT NOT NULL CHECK(polarity IN ('positive', 'negative')),
                    origin TEXT NOT NULL CHECK(origin IN ('direct', 'coreferential', 'inferred')),
                    qualifiers_json TEXT NOT NULL,
                    confidence REAL CHECK(confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0)),
                    status TEXT NOT NULL CHECK(status IN ('proposed', 'supported', 'ambiguous', 'rejected', 'unresolved')),
                    metadata_json TEXT NOT NULL
                );
                CREATE TABLE assertion_evidence (
                    assertion_id TEXT NOT NULL REFERENCES assertions(id) ON DELETE CASCADE,
                    span_order INTEGER NOT NULL CHECK(span_order >= 0),
                    document_id TEXT NOT NULL,
                    section_id TEXT NOT NULL,
                    block_id TEXT NOT NULL,
                    chunk_id TEXT,
                    start_offset INTEGER NOT NULL CHECK(start_offset >= 0),
                    end_offset INTEGER NOT NULL CHECK(end_offset > start_offset),
                    quoted_text TEXT NOT NULL,
                    offset_unit TEXT NOT NULL,
                    PRIMARY KEY (assertion_id, span_order)
                );
                CREATE TABLE relationships (
                    id TEXT PRIMARY KEY,
                    subject_id TEXT NOT NULL REFERENCES entities(id),
                    predicate TEXT NOT NULL,
                    object_id TEXT NOT NULL REFERENCES entities(id),
                    directionality TEXT NOT NULL CHECK(directionality IN ('directed', 'symmetric')),
                    originating_assertion_id TEXT REFERENCES assertions(id),
                    qualifiers_json TEXT NOT NULL,
                    metadata_json TEXT NOT NULL
                );
                CREATE INDEX idx_entities_name ON entities(canonical_name);
                CREATE INDEX idx_aliases_alias ON entity_aliases(alias);
                CREATE INDEX idx_mentions_doc_blk ON mentions(document_id, block_id);
                CREATE INDEX idx_assertions_status ON assertions(status);
                CREATE INDEX idx_assertions_subj ON assertions(subject_id);
                CREATE INDEX idx_assertions_obj ON assertions(object_id);
                CREATE INDEX idx_rel_subj ON relationships(subject_id);
                CREATE INDEX idx_rel_obj ON relationships(object_id);
                CREATE INDEX idx_rel_pred ON relationships(predicate);
                """
            )
            conn.execute(
                "INSERT INTO schema_metadata (key, value) VALUES ('schema_version', ?)",
                (KNOWLEDGE_SCHEMA_VERSION,),
            )

    def get_schema_version(self) -> str:
        conn = self._ensure_open()
        row = conn.execute(
            "SELECT value FROM schema_metadata WHERE key = 'schema_version'"
        ).fetchone()
        if not row:
            raise UnsupportedKnowledgeSchemaError("Missing schema_version metadata.")
        return str(row[0])

    def check_integrity(self) -> Tuple[str, List[Tuple[Any, ...]]]:
        conn = self._ensure_open()
        integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
        fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        return integrity, fk_violations

    # --- Entity operations ---

    def put_entity(self, entity: Entity) -> None:
        validate_entity(entity)
        conn = self._ensure_open()
        try:
            with conn:
                conn.execute(
                    "INSERT INTO entities (id, canonical_name, entity_type, metadata_json) VALUES (?, ?, ?, ?)",
                    (entity.id, entity.canonical_name, entity.entity_type, _dumps_canonical(entity.metadata)),
                )
                for alias in entity.aliases:
                    conn.execute(
                        "INSERT INTO entity_aliases (entity_id, alias) VALUES (?, ?)",
                        (entity.id, alias),
                    )
        except sqlite3.IntegrityError as exc:
            raise DuplicateRecordError(f"Failed to insert entity '{entity.id}': {exc}") from exc

    def _row_to_entity(self, row: Tuple[Any, ...]) -> Entity:
        conn = self._ensure_open()
        alias_rows = conn.execute(
            "SELECT alias FROM entity_aliases WHERE entity_id = ? ORDER BY alias ASC",
            (row[0],),
        ).fetchall()
        return Entity(
            id=row[0],
            canonical_name=row[1],
            entity_type=row[2],
            aliases=tuple(r[0] for r in alias_rows),
            metadata=_loads_dict(row[3]),
        )

    def get_entity(self, entity_id: str) -> Optional[Entity]:
        conn = self._ensure_open()
        row = conn.execute(
            "SELECT id, canonical_name, entity_type, metadata_json FROM entities WHERE id = ?",
            (entity_id,),
        ).fetchone()
        return self._row_to_entity(row) if row else None

    def list_entities(self) -> Tuple[Entity, ...]:
        conn = self._ensure_open()
        rows = conn.execute(
            "SELECT id, canonical_name, entity_type, metadata_json FROM entities ORDER BY id ASC"
        ).fetchall()
        return tuple(self._row_to_entity(r) for r in rows)

    def find_entities_by_name(self, canonical_name: str) -> Tuple[Entity, ...]:
        conn = self._ensure_open()
        rows = conn.execute(
            "SELECT id, canonical_name, entity_type, metadata_json FROM entities WHERE LOWER(canonical_name) = LOWER(?) ORDER BY id ASC",
            (canonical_name,),
        ).fetchall()
        return tuple(self._row_to_entity(r) for r in rows)

    def find_entities_by_alias(self, alias: str) -> Tuple[Entity, ...]:
        conn = self._ensure_open()
        rows = conn.execute(
            """
            SELECT e.id, e.canonical_name, e.entity_type, e.metadata_json
            FROM entities e
            JOIN entity_aliases a ON e.id = a.entity_id
            WHERE LOWER(a.alias) = LOWER(?)
            ORDER BY e.id ASC
            """,
            (alias,),
        ).fetchall()
        return tuple(self._row_to_entity(r) for r in rows)

    # --- Mention operations ---

    def put_mention(self, mention: EntityMention) -> None:
        if not mention.id or not mention.id.strip():
            raise KnowledgeValidationError("EntityMention.id must be non-empty.")
        validate_evidence_span(mention.evidence)
        ev = mention.evidence
        conn = self._ensure_open()
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO mentions (
                        id, surface_text, entity_type_hint, document_id, section_id,
                        block_id, chunk_id, start_offset, end_offset, quoted_text,
                        offset_unit, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        mention.id, mention.surface_text, mention.entity_type_hint,
                        ev.document_id, ev.section_id, ev.block_id, ev.chunk_id,
                        ev.start_offset, ev.end_offset, ev.quoted_text, ev.offset_unit,
                        _dumps_canonical(mention.metadata),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise DuplicateRecordError(f"Failed to insert mention '{mention.id}': {exc}") from exc

    def _row_to_mention(self, row: Tuple[Any, ...]) -> EntityMention:
        span = EvidenceSpan(
            document_id=row[3], section_id=row[4], block_id=row[5], chunk_id=row[6],
            start_offset=row[7], end_offset=row[8], quoted_text=row[9], offset_unit=row[10],
        )
        return EntityMention(
            id=row[0], surface_text=row[1], entity_type_hint=row[2],
            evidence=span, metadata=_loads_dict(row[11]),
        )

    def get_mention(self, mention_id: str) -> Optional[EntityMention]:
        conn = self._ensure_open()
        row = conn.execute(
            """
            SELECT id, surface_text, entity_type_hint, document_id, section_id,
                   block_id, chunk_id, start_offset, end_offset, quoted_text,
                   offset_unit, metadata_json
            FROM mentions WHERE id = ?
            """,
            (mention_id,),
        ).fetchone()
        return self._row_to_mention(row) if row else None

    def list_mentions(self) -> Tuple[EntityMention, ...]:
        conn = self._ensure_open()
        rows = conn.execute(
            """
            SELECT id, surface_text, entity_type_hint, document_id, section_id,
                   block_id, chunk_id, start_offset, end_offset, quoted_text,
                   offset_unit, metadata_json
            FROM mentions ORDER BY id ASC
            """
        ).fetchall()
        return tuple(self._row_to_mention(r) for r in rows)

    # --- Assertion & Evidence operations ---

    def put_assertion(self, assertion: Assertion) -> None:
        validate_assertion(assertion)
        conn = self._ensure_open()
        known = {
            r[0]
            for r in conn.execute(
                "SELECT id FROM entities WHERE id IN (?, ?)",
                (assertion.subject_id, assertion.object_id),
            ).fetchall()
        }
        validate_assertion(assertion, known_entity_ids=known)

        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO assertions (
                        id, subject_id, predicate, object_id, polarity, origin,
                        qualifiers_json, confidence, status, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        assertion.id, assertion.subject_id, assertion.predicate,
                        assertion.object_id, assertion.polarity, assertion.origin,
                        _dumps_canonical(assertion.qualifiers), assertion.confidence,
                        assertion.status, _dumps_canonical(assertion.metadata),
                    ),
                )
                for idx, ev in enumerate(assertion.evidence):
                    conn.execute(
                        """
                        INSERT INTO assertion_evidence (
                            assertion_id, span_order, document_id, section_id, block_id,
                            chunk_id, start_offset, end_offset, quoted_text, offset_unit
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            assertion.id, idx, ev.document_id, ev.section_id, ev.block_id,
                            ev.chunk_id, ev.start_offset, ev.end_offset, ev.quoted_text, ev.offset_unit,
                        ),
                    )
        except sqlite3.IntegrityError as exc:
            raise DuplicateRecordError(f"Failed to insert assertion '{assertion.id}': {exc}") from exc

    def update_assertion_status(self, assertion_id: str, new_status: str) -> None:
        if new_status not in AssertionStatus.VALID:
            raise KnowledgeValidationError(f"Invalid AssertionStatus {new_status!r}.")
        conn = self._ensure_open()
        with conn:
            cur = conn.execute(
                "UPDATE assertions SET status = ? WHERE id = ?",
                (new_status, assertion_id),
            )
            if cur.rowcount == 0:
                raise KnowledgeValidationError(f"Unknown assertion_id '{assertion_id}'.")

    def get_evidence_for_assertion(self, assertion_id: str) -> Tuple[EvidenceSpan, ...]:
        conn = self._ensure_open()
        rows = conn.execute(
            """
            SELECT document_id, section_id, block_id, chunk_id, start_offset,
                   end_offset, quoted_text, offset_unit
            FROM assertion_evidence
            WHERE assertion_id = ?
            ORDER BY span_order ASC
            """,
            (assertion_id,),
        ).fetchall()
        return tuple(
            EvidenceSpan(
                document_id=r[0], section_id=r[1], block_id=r[2], chunk_id=r[3],
                start_offset=r[4], end_offset=r[5], quoted_text=r[6], offset_unit=r[7],
            )
            for r in rows
        )

    def _row_to_assertion(self, row: Tuple[Any, ...]) -> Assertion:
        ev = self.get_evidence_for_assertion(row[0])
        return Assertion(
            id=row[0], subject_id=row[1], predicate=row[2], object_id=row[3],
            polarity=row[4], origin=row[5], qualifiers=_loads_dict(row[6]),
            confidence=row[7], evidence=ev, status=row[8], metadata=_loads_dict(row[9]),
        )

    def get_assertion(self, assertion_id: str) -> Optional[Assertion]:
        conn = self._ensure_open()
        row = conn.execute(
            """
            SELECT id, subject_id, predicate, object_id, polarity, origin,
                   qualifiers_json, confidence, status, metadata_json
            FROM assertions WHERE id = ?
            """,
            (assertion_id,),
        ).fetchone()
        return self._row_to_assertion(row) if row else None

    def list_assertions(self, status: Optional[str] = None) -> Tuple[Assertion, ...]:
        conn = self._ensure_open()
        if status is None:
            rows = conn.execute(
                """
                SELECT id, subject_id, predicate, object_id, polarity, origin,
                       qualifiers_json, confidence, status, metadata_json
                FROM assertions ORDER BY id ASC
                """
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, subject_id, predicate, object_id, polarity, origin,
                       qualifiers_json, confidence, status, metadata_json
                FROM assertions WHERE status = ? ORDER BY id ASC
                """,
                (status,),
            ).fetchall()
        return tuple(self._row_to_assertion(r) for r in rows)

    def list_assertions_for_entity(self, entity_id: str) -> Tuple[Assertion, ...]:
        conn = self._ensure_open()
        rows = conn.execute(
            """
            SELECT id, subject_id, predicate, object_id, polarity, origin,
                   qualifiers_json, confidence, status, metadata_json
            FROM assertions
            WHERE subject_id = ? OR object_id = ?
            ORDER BY id ASC
            """,
            (entity_id, entity_id),
        ).fetchall()
        return tuple(self._row_to_assertion(r) for r in rows)

    # --- Relationship operations ---

    def put_relationship(self, relationship: Relationship) -> None:
        self._insert_relationship(relationship, originating_assertion_id=None)

    def _insert_relationship(
        self, relationship: Relationship, originating_assertion_id: Optional[str]
    ) -> None:
        validate_relationship(relationship)
        conn = self._ensure_open()
        known = {
            r[0]
            for r in conn.execute(
                "SELECT id FROM entities WHERE id IN (?, ?)",
                (relationship.subject_id, relationship.object_id),
            ).fetchall()
        }
        validate_relationship(relationship, known_entity_ids=known)
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO relationships (
                        id, subject_id, predicate, object_id, directionality,
                        originating_assertion_id, qualifiers_json, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        relationship.id, relationship.subject_id, relationship.predicate,
                        relationship.object_id, relationship.directionality,
                        originating_assertion_id, _dumps_canonical(relationship.qualifiers),
                        _dumps_canonical(relationship.metadata),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise DuplicateRecordError(f"Failed to insert relationship '{relationship.id}': {exc}") from exc

    def _row_to_relationship(self, row: Tuple[Any, ...]) -> Relationship:
        return Relationship(
            id=row[0], subject_id=row[1], predicate=row[2], object_id=row[3],
            directionality=row[4], qualifiers=_loads_dict(row[6]), metadata=_loads_dict(row[7]),
        )

    def list_relationships(self) -> Tuple[Relationship, ...]:
        conn = self._ensure_open()
        rows = conn.execute(
            """
            SELECT id, subject_id, predicate, object_id, directionality,
                   originating_assertion_id, qualifiers_json, metadata_json
            FROM relationships ORDER BY id ASC
            """
        ).fetchall()
        return tuple(self._row_to_relationship(r) for r in rows)

    def list_relationships_by_subject(self, subject_id: str) -> Tuple[Relationship, ...]:
        conn = self._ensure_open()
        rows = conn.execute(
            """
            SELECT id, subject_id, predicate, object_id, directionality,
                   originating_assertion_id, qualifiers_json, metadata_json
            FROM relationships WHERE subject_id = ? ORDER BY id ASC
            """,
            (subject_id,),
        ).fetchall()
        return tuple(self._row_to_relationship(r) for r in rows)

    def list_relationships_by_object(self, object_id: str) -> Tuple[Relationship, ...]:
        conn = self._ensure_open()
        rows = conn.execute(
            """
            SELECT id, subject_id, predicate, object_id, directionality,
                   originating_assertion_id, qualifiers_json, metadata_json
            FROM relationships WHERE object_id = ? ORDER BY id ASC
            """,
            (object_id,),
        ).fetchall()
        return tuple(self._row_to_relationship(r) for r in rows)

    def list_relationships_by_predicate(self, predicate: str) -> Tuple[Relationship, ...]:
        conn = self._ensure_open()
        rows = conn.execute(
            """
            SELECT id, subject_id, predicate, object_id, directionality,
                   originating_assertion_id, qualifiers_json, metadata_json
            FROM relationships WHERE predicate = ? ORDER BY id ASC
            """,
            (predicate,),
        ).fetchall()
        return tuple(self._row_to_relationship(r) for r in rows)

    def get_evidence_for_relationship(self, relationship_id: str) -> Tuple[EvidenceSpan, ...]:
        conn = self._ensure_open()
        row = conn.execute(
            "SELECT originating_assertion_id FROM relationships WHERE id = ?",
            (relationship_id,),
        ).fetchone()
        if not row or not row[0]:
            return ()
        return self.get_evidence_for_assertion(row[0])

    def promote_assertion(
        self,
        assertion_id: str,
        relationship_id: str,
        directionality: str = Directionality.DIRECTED,
    ) -> Relationship:
        asr = self.get_assertion(assertion_id)
        if asr is None:
            raise KnowledgeValidationError(f"Unknown assertion_id '{assertion_id}'.")
        if asr.status != AssertionStatus.SUPPORTED:
            raise KnowledgeValidationError(
                f"Cannot promote assertion '{assertion_id}' with status '{asr.status}'; must be 'supported'."
            )
        if asr.polarity != AssertionPolarity.POSITIVE:
            raise KnowledgeValidationError(
                f"Cannot promote negative assertion '{assertion_id}' into an affirmative Relationship."
            )
        rel = Relationship(
            id=relationship_id,
            subject_id=asr.subject_id,
            predicate=asr.predicate,
            object_id=asr.object_id,
            directionality=directionality,
            qualifiers=asr.qualifiers,
            metadata={"promoted_from_assertion": asr.id},
        )
        self._insert_relationship(rel, originating_assertion_id=asr.id)
        return rel

    # --- Atomic ExtractionResult persistence ---

    def persist_extraction_result(self, result: "ExtractionResult") -> None:
        """Atomically persist all entities, mentions, and proposed assertions from an ExtractionResult."""
        for ent in result.entities:
            validate_entity(ent)
        entity_ids = {e.id for e in result.entities}
        for m in result.mentions:
            validate_evidence_span(m.evidence)
        for a in result.assertions:
            validate_assertion(a, known_entity_ids=entity_ids)

        conn = self._ensure_open()
        try:
            with conn:
                for ent in result.entities:
                    conn.execute(
                        "INSERT INTO entities (id, canonical_name, entity_type, metadata_json) VALUES (?, ?, ?, ?)",
                        (ent.id, ent.canonical_name, ent.entity_type, _dumps_canonical(ent.metadata)),
                    )
                    for alias in ent.aliases:
                        conn.execute(
                            "INSERT INTO entity_aliases (entity_id, alias) VALUES (?, ?)",
                            (ent.id, alias),
                        )
                for m in result.mentions:
                    ev = m.evidence
                    conn.execute(
                        """
                        INSERT INTO mentions (
                            id, surface_text, entity_type_hint, document_id, section_id,
                            block_id, chunk_id, start_offset, end_offset, quoted_text,
                            offset_unit, metadata_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            m.id, m.surface_text, m.entity_type_hint,
                            ev.document_id, ev.section_id, ev.block_id, ev.chunk_id,
                            ev.start_offset, ev.end_offset, ev.quoted_text, ev.offset_unit,
                            _dumps_canonical(m.metadata),
                        ),
                    )
                for a in result.assertions:
                    conn.execute(
                        """
                        INSERT INTO assertions (
                            id, subject_id, predicate, object_id, polarity, origin,
                            qualifiers_json, confidence, status, metadata_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            a.id, a.subject_id, a.predicate, a.object_id, a.polarity, a.origin,
                            _dumps_canonical(a.qualifiers), a.confidence, a.status,
                            _dumps_canonical(a.metadata),
                        ),
                    )
                    for idx, ev in enumerate(a.evidence):
                        conn.execute(
                            """
                            INSERT INTO assertion_evidence (
                                assertion_id, span_order, document_id, section_id, block_id,
                                chunk_id, start_offset, end_offset, quoted_text, offset_unit
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                a.id, idx, ev.document_id, ev.section_id, ev.block_id,
                                ev.chunk_id, ev.start_offset, ev.end_offset, ev.quoted_text, ev.offset_unit,
                            ),
                        )
        except sqlite3.IntegrityError as exc:
            raise DuplicateRecordError(f"Atomic persist_extraction_result failed and rolled back: {exc}") from exc
