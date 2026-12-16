"""PostgreSQL implementation of the document store, knowledge store and search index (one schema, one
transaction per call). Every query that returns content filters by document ACL and skips deleted documents."""

import json
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from psycopg import Connection, sql
from psycopg.rows import TupleRow

from kb.application.ports import ChunkText, EmbeddingSpace, StoredChunk
from kb.domain.model import (
    Community,
    EntityView,
    ExtractedEntity,
    ExtractedRelation,
    Extraction,
    MergeCandidate,
    MergeOutcome,
    ParsedDocument,
    Principal,
    RejectedFact,
    Rejection,
    RelationView,
    SearchHit,
)
from kb.domain.ontology import local_name
from kb.domain.ontology_versions import OntologySnapshot
from kb.domain.text import TextChunk, normalize_label
from kb.infrastructure.db import Database, vector_literal


def _one(row: tuple[object, ...] | None) -> tuple[object, ...]:
    if row is None:
        raise LookupError("statement returned no row")
    return row


VISIBLE = sql.SQL("d.deleted_at IS NULL AND (d.acl = '{}' OR d.acl && %(groups)s::text[])")
SIMILAR_NAME = 0.45


def extraction_json(extraction: Extraction) -> dict[str, Any]:
    return {
        "entities": [[e.name, e.class_iri] for e in extraction.entities],
        "relations": [[r.subject, r.relation_iri, r.object] for r in extraction.relations],
    }


def extraction_from_json(data: Mapping[str, Any]) -> Extraction:
    return Extraction(
        tuple(ExtractedEntity(str(n), str(c)) for n, c in data.get("entities", [])),
        tuple(ExtractedRelation(str(s), str(r), str(o)) for s, r, o in data.get("relations", [])),
    )


class PostgresStore:
    def __init__(self, database: Database) -> None:
        self._db = database
        self._spaces: dict[str, int] = {}

    # --- embedding spaces ------------------------------------------------------------------------------

    def _space_id(self, connection: Connection[TupleRow], space: EmbeddingSpace) -> int:
        if space.name in self._spaces:
            return self._spaces[space.name]
        row = connection.execute(
            "SELECT id, model, dimensions FROM embedding_space WHERE name = %s", (space.name,)
        ).fetchone()
        if row is None:
            row = connection.execute(
                "INSERT INTO embedding_space (name, model, dimensions) VALUES (%s, %s, %s) "
                "ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name RETURNING id, model, dimensions",
                (space.name, space.model, space.dimensions),
            ).fetchone()
        stored = _one(row)
        space_id, model, dimensions = int(str(stored[0])), str(stored[1]), int(str(stored[2]))
        if (model, dimensions) != (space.model, space.dimensions):
            raise ValueError(
                f"embedding space {space.name} holds {model}/{dimensions}, not {space.model}/{space.dimensions}: "
                "use a new EMBEDDING_SPACE name for a new model"
            )
        with self._db.as_owner(connection):  # index DDL needs the table owner
            for table in ("chunk_embedding", "entity_embedding"):
                connection.execute(
                    sql.SQL(
                        "CREATE INDEX IF NOT EXISTS {index} ON {table} "
                        "USING hnsw ((embedding::halfvec({dims})) halfvec_cosine_ops) WHERE space_id = {space}"
                    ).format(
                        index=sql.Identifier(f"{table}_hnsw_{space_id}"),
                        table=sql.Identifier(table),
                        dims=sql.Literal(space.dimensions),
                        space=sql.Literal(space_id),
                    )
                )
        self._spaces[space.name] = space_id
        return space_id

    def _store_vectors(
        self, table: str, key: str, space: EmbeddingSpace, vectors: Mapping[int, Sequence[float]]
    ) -> None:
        if not vectors:
            return
        with self._db.transaction() as connection:
            space_id = self._space_id(connection, space)
            statement = sql.SQL(
                "INSERT INTO {table} ({key}, space_id, embedding) VALUES (%s, %s, %s::halfvec) "
                "ON CONFLICT ({key}, space_id) DO UPDATE SET embedding = EXCLUDED.embedding"
            ).format(table=sql.Identifier(table), key=sql.Identifier(key))
            with connection.cursor() as cursor:
                cursor.executemany(statement, [(item, space_id, vector_literal(v)) for item, v in vectors.items()])

    # --- DocumentStore -----------------------------------------------------------------------------------

    def ensure_source(self, source_id: str, connector: str) -> None:
        with self._db.transaction() as connection:
            connection.execute(
                "INSERT INTO source (id, connector) VALUES (%s, %s) "
                "ON CONFLICT (tenant_id, id) DO UPDATE SET connector = EXCLUDED.connector",
                (source_id, connector),
            )

    def document_hash(self, source_id: str, uri: str) -> str | None:
        with self._db.transaction() as connection:
            row = connection.execute(
                "SELECT content_hash FROM document WHERE source_id = %s AND uri = %s AND deleted_at IS NULL",
                (source_id, uri),
            ).fetchone()
        return str(row[0]) if row else None

    def save_document(self, source_id: str, document: ParsedDocument) -> int:
        with self._db.transaction() as connection:
            row = connection.execute(
                "INSERT INTO document (source_id, uri, title, acl, metadata) VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (tenant_id, source_id, uri) DO UPDATE SET title = EXCLUDED.title, acl = EXCLUDED.acl, "
                "metadata = EXCLUDED.metadata, deleted_at = NULL, updated_at = now(), version = document.version + 1 "
                "RETURNING id",
                (source_id, document.uri, document.title, list(document.acl), json.dumps(dict(document.metadata))),
            ).fetchone()
        return int(str(_one(row)[0]))

    def chunks_of(self, document_id: int) -> list[StoredChunk]:
        with self._db.transaction() as connection:
            rows = connection.execute(
                "SELECT id, ordinal, content_hash, context_version FROM chunk WHERE document_id = %s ORDER BY ordinal",
                (document_id,),
            ).fetchall()
        return [StoredChunk(int(r[0]), int(r[1]), str(r[2]), str(r[3])) for r in rows]

    def apply_chunk_changes(
        self,
        document_id: int,
        keep: Mapping[int, int],
        insert: Sequence[TextChunk],
        delete: Sequence[int],
        content_hash: str,
    ) -> list[int]:
        with self._db.transaction() as connection:
            if delete:
                connection.execute(
                    "DELETE FROM chunk WHERE document_id = %s AND id = ANY(%s)", (document_id, list(delete))
                )
            with connection.cursor() as cursor:
                cursor.executemany(
                    "UPDATE chunk SET ordinal = %s WHERE id = %s AND document_id = %s",
                    [(ordinal, chunk_id, document_id) for chunk_id, ordinal in keep.items()],
                )
            new_ids: list[int] = []
            for chunk in insert:
                row = connection.execute(
                    "INSERT INTO chunk (document_id, ordinal, heading, content, content_hash) "
                    "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                    (document_id, chunk.ordinal, chunk.heading, chunk.content, chunk.content_hash),
                ).fetchone()
                new_ids.append(int(str(_one(row)[0])))
            connection.execute("UPDATE document SET content_hash = %s WHERE id = %s", (content_hash, document_id))
        return new_ids

    def delete_missing_documents(self, source_id: str, seen_uris: set[str]) -> int:
        """Tombstone documents the source no longer lists; their chunks (and so their evidence) go now."""
        with self._db.transaction() as connection:
            rows = connection.execute(
                "UPDATE document SET deleted_at = now(), content_hash = '' "
                "WHERE source_id = %s AND deleted_at IS NULL AND NOT (uri = ANY(%s)) RETURNING id",
                (source_id, sorted(seen_uris)),
            ).fetchall()
            ids = [int(r[0]) for r in rows]
            if ids:
                connection.execute("DELETE FROM chunk WHERE document_id = ANY(%s)", (ids,))
        return len(ids)

    def chunk_texts(self, chunk_ids: Sequence[int]) -> list[ChunkText]:
        with self._db.transaction() as connection:
            rows = connection.execute(
                "SELECT c.id, d.uri, c.heading, c.content, c.context FROM chunk c "
                "JOIN document d ON d.id = c.document_id WHERE c.id = ANY(%s) AND d.deleted_at IS NULL",
                (list(chunk_ids),),
            ).fetchall()
        order = {chunk_id: position for position, chunk_id in enumerate(chunk_ids)}
        texts = [ChunkText(int(r[0]), str(r[1]), str(r[2]), str(r[3]), str(r[4])) for r in rows]
        return sorted(texts, key=lambda t: order[t.id])

    def set_chunk_contexts(self, contexts: Mapping[int, str], version: str) -> None:
        with self._db.transaction() as connection, connection.cursor() as cursor:
            cursor.executemany(
                "UPDATE chunk SET context = %s, context_version = %s WHERE id = %s",
                [(context, version, chunk_id) for chunk_id, context in contexts.items()],
            )

    def store_chunk_embeddings(self, space: EmbeddingSpace, vectors: Mapping[int, Sequence[float]]) -> None:
        self._store_vectors("chunk_embedding", "chunk_id", space, vectors)

    def chunks_without_embedding(self, space: EmbeddingSpace, limit: int) -> list[ChunkText]:
        with self._db.transaction() as connection:
            space_id = self._space_id(connection, space)
            rows = connection.execute(
                "SELECT c.id, d.uri, c.heading, c.content, c.context FROM chunk c "
                "JOIN document d ON d.id = c.document_id WHERE d.deleted_at IS NULL AND NOT EXISTS "
                "(SELECT 1 FROM chunk_embedding e WHERE e.chunk_id = c.id AND e.space_id = %s) ORDER BY c.id LIMIT %s",
                (space_id, limit),
            ).fetchall()
        return [ChunkText(int(r[0]), str(r[1]), str(r[2]), str(r[3]), str(r[4])) for r in rows]

    def chunks_not_extracted(self, extractor: str, limit: int) -> list[tuple[int, str]]:
        with self._db.transaction() as connection:
            rows = connection.execute(
                "SELECT c.id, d.source_id FROM chunk c JOIN document d ON d.id = c.document_id "
                "WHERE d.deleted_at IS NULL AND NOT EXISTS "
                "(SELECT 1 FROM extraction_run r WHERE r.chunk_id = c.id AND r.extractor = %s) ORDER BY c.id LIMIT %s",
                (extractor, limit),
            ).fetchall()
        return [(int(r[0]), str(r[1])) for r in rows]

    # --- KnowledgeStore ------------------------------------------------------------------------------------

    def is_extracted(self, chunk_id: int, extractor: str) -> bool:
        with self._db.transaction() as connection:
            row = connection.execute(
                "SELECT 1 FROM extraction_run WHERE chunk_id = %s AND extractor = %s", (chunk_id, extractor)
            ).fetchone()
        return row is not None

    def resolve_entity(self, name: str, class_iri: str, concept_iri: str | None) -> tuple[int, bool]:
        normalized = normalize_label(name)
        with self._db.transaction() as connection:
            if concept_iri:
                row = connection.execute(
                    "SELECT id FROM entity WHERE class_iri = %s AND concept_iri = %s", (class_iri, concept_iri)
                ).fetchone()
                if row:
                    return int(row[0]), False
            alias = connection.execute(
                "SELECT entity_id FROM entity_alias WHERE class_iri = %s AND normalized = %s", (class_iri, normalized)
            ).fetchone()
            if alias:
                return int(alias[0]), False
            row = connection.execute(
                "INSERT INTO entity (class_iri, name, normalized, concept_iri) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (tenant_id, class_iri, normalized) DO NOTHING RETURNING id",
                (class_iri, name, normalized, concept_iri),
            ).fetchone()
            if row:
                return int(row[0]), True
            existing = connection.execute(
                "SELECT id FROM entity WHERE class_iri = %s AND normalized = %s", (class_iri, normalized)
            ).fetchone()
        return int(str(_one(existing)[0])), False

    def upsert_relation(
        self,
        relation_iri: str,
        subject_id: int,
        object_id: int,
        valid_from: date | None = None,
        valid_to: date | None = None,
    ) -> int:
        with self._db.transaction() as connection:
            row = connection.execute(
                "INSERT INTO relation (relation_iri, subject_id, object_id, valid_from, valid_to) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (relation_iri, subject_id, object_id) DO UPDATE SET "
                "valid_from = COALESCE(EXCLUDED.valid_from, relation.valid_from), "
                "valid_to = COALESCE(EXCLUDED.valid_to, relation.valid_to) RETURNING id",
                (relation_iri, subject_id, object_id, valid_from, valid_to),
            ).fetchone()
        return int(str(_one(row)[0]))

    def add_evidence(
        self, chunk_id: int, extractor: str, entity_ids: Sequence[int], relation_ids: Sequence[int]
    ) -> None:
        with self._db.transaction() as connection, connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO evidence (chunk_id, extractor, entity_id) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                [(chunk_id, extractor, entity_id) for entity_id in entity_ids],
            )
            cursor.executemany(
                "INSERT INTO evidence (chunk_id, extractor, relation_id) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                [(chunk_id, extractor, relation_id) for relation_id in relation_ids],
            )
            cursor.execute(
                "INSERT INTO extraction_run (chunk_id, extractor) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (chunk_id, extractor),
            )

    def save_rejections(self, chunk_id: int, extractor: str, rejections: Sequence[Rejection]) -> None:
        if not rejections:
            return
        with self._db.transaction() as connection, connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO rejected_fact (chunk_id, extractor, item, reason, fact) VALUES (%s, %s, %s, %s, %s)",
                [(chunk_id, extractor, r.item, r.reason, json.dumps(extraction_json(r.fact))) for r in rejections],
            )

    def prune_orphans(self) -> tuple[list[int], list[int]]:
        with self._db.transaction() as connection:
            relations = connection.execute(
                "DELETE FROM relation r WHERE NOT EXISTS "
                "(SELECT 1 FROM evidence e WHERE e.relation_id = r.id) RETURNING id"
            ).fetchall()
            entities = connection.execute(
                "DELETE FROM entity n WHERE NOT EXISTS (SELECT 1 FROM evidence e WHERE e.entity_id = n.id) "
                "AND NOT EXISTS (SELECT 1 FROM relation r WHERE r.subject_id = n.id OR r.object_id = n.id) RETURNING id"
            ).fetchall()
        return [int(r[0]) for r in relations], [int(r[0]) for r in entities]

    def relation_endpoints(self, relation_ids: Sequence[int]) -> list[RelationView]:
        with self._db.transaction() as connection:
            rows = connection.execute(
                "SELECT id, relation_iri, subject_id, object_id, valid_from, valid_to FROM relation "
                "WHERE id = ANY(%s) ORDER BY id",
                (list(relation_ids),),
            ).fetchall()
        return [RelationView(int(r[0]), str(r[1]), int(r[2]), int(r[3]), (), r[4], r[5]) for r in rows]

    def all_relations(self) -> list[RelationView]:
        with self._db.transaction() as connection:
            rows = connection.execute(
                "SELECT id, relation_iri, subject_id, object_id, valid_from, valid_to FROM relation ORDER BY id"
            ).fetchall()
        return [RelationView(int(r[0]), str(r[1]), int(r[2]), int(r[3]), (), r[4], r[5]) for r in rows]

    def all_entity_ids(self) -> list[int]:
        with self._db.transaction() as connection:
            return [int(r[0]) for r in connection.execute("SELECT id FROM entity ORDER BY id").fetchall()]

    def store_entity_embeddings(self, space: EmbeddingSpace, vectors: Mapping[int, Sequence[float]]) -> None:
        self._store_vectors("entity_embedding", "entity_id", space, vectors)

    def entities(self, entity_ids: Sequence[int]) -> list[EntityView]:
        with self._db.transaction() as connection:
            rows = connection.execute(
                "SELECT id, name, class_iri, concept_iri FROM entity WHERE id = ANY(%s)", (list(entity_ids),)
            ).fetchall()
        by_id = {int(r[0]): EntityView(int(r[0]), str(r[1]), str(r[2]), r[3]) for r in rows}
        return [by_id[i] for i in dict.fromkeys(entity_ids) if i in by_id]

    def entities_by_label(self, label: str, limit: int) -> list[EntityView]:
        normalized = normalize_label(label)
        with self._db.transaction() as connection:
            rows = connection.execute(
                "SELECT id, name, class_iri, concept_iri FROM entity "
                "WHERE normalized = %(q)s OR word_similarity(normalized, %(q)s) >= %(min)s "
                "ORDER BY normalized = %(q)s DESC, word_similarity(normalized, %(q)s) DESC, id LIMIT %(limit)s",
                {"q": normalized, "min": SIMILAR_NAME, "limit": limit},
            ).fetchall()
        return [EntityView(int(r[0]), str(r[1]), str(r[2]), r[3]) for r in rows]

    def facts(self) -> tuple[list[EntityView], list[RelationView]]:
        """Every entity and relation (for SHACL validation of the whole graph)."""
        with self._db.transaction() as connection:
            entities = connection.execute("SELECT id, name, class_iri, concept_iri FROM entity ORDER BY id").fetchall()
        return [EntityView(int(r[0]), str(r[1]), str(r[2]), r[3]) for r in entities], self.all_relations()

    # --- SearchIndex ---------------------------------------------------------------------------------------

    def text_search(self, terms: Sequence[str], principal: Principal, limit: int) -> list[int]:
        # Any of the terms (OR); a multi-word term matches as a phrase. Terms are SQL literals, so their
        # characters cannot change the query.
        if not terms:
            return []
        query = sql.SQL(" || ").join(
            sql.SQL("phraseto_tsquery('public.kb_text', {})").format(sql.Literal(term)) for term in terms
        )
        with self._db.transaction() as connection:
            rows = connection.execute(
                sql.SQL(
                    "WITH q AS (SELECT {query} AS query) "
                    "SELECT c.id FROM chunk c JOIN document d ON d.id = c.document_id, q "
                    "WHERE c.tsv @@ q.query AND {visible} "
                    "ORDER BY ts_rank_cd(c.tsv, q.query) DESC, c.id LIMIT %(limit)s"
                ).format(query=query, visible=VISIBLE),
                {"groups": sorted(principal.groups), "limit": limit},
            ).fetchall()
        return [int(r[0]) for r in rows]

    def vector_search(
        self, space: EmbeddingSpace, vector: Sequence[float], principal: Principal, limit: int
    ) -> list[int]:
        with self._db.transaction() as connection:
            space_id = self._space_id(connection, space)
            # Keep scanning the HNSW index until enough rows pass the ACL filter (pgvector iterative scan).
            connection.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
            rows = connection.execute(
                sql.SQL(
                    "SELECT e.chunk_id FROM chunk_embedding e JOIN chunk c ON c.id = e.chunk_id "
                    "JOIN document d ON d.id = c.document_id "
                    "WHERE e.space_id = %(space)s AND {visible} "
                    "ORDER BY e.embedding::halfvec({dims}) <=> %(vector)s::halfvec({dims}) LIMIT %(limit)s"
                ).format(visible=VISIBLE, dims=sql.Literal(space.dimensions)),
                {
                    "space": space_id,
                    "groups": sorted(principal.groups),
                    "vector": vector_literal(vector),
                    "limit": limit,
                },
            ).fetchall()
        return [int(r[0]) for r in rows]

    def entity_vector_search(self, space: EmbeddingSpace, vector: Sequence[float], limit: int) -> list[int]:
        with self._db.transaction() as connection:
            space_id = self._space_id(connection, space)
            rows = connection.execute(
                sql.SQL(
                    "SELECT entity_id FROM entity_embedding WHERE space_id = %(space)s "
                    "ORDER BY embedding::halfvec({dims}) <=> %(vector)s::halfvec({dims}) LIMIT %(limit)s"
                ).format(dims=sql.Literal(space.dimensions)),
                {"space": space_id, "vector": vector_literal(vector), "limit": limit},
            ).fetchall()
        return [int(r[0]) for r in rows]

    def hits(self, chunk_ids: Sequence[int], principal: Principal) -> list[SearchHit]:
        with self._db.transaction() as connection:
            rows = connection.execute(
                sql.SQL(
                    "SELECT c.id, d.uri, d.title, c.heading, c.content FROM chunk c "
                    "JOIN document d ON d.id = c.document_id WHERE c.id = ANY(%(ids)s) AND {visible}"
                ).format(visible=VISIBLE),
                {"ids": list(chunk_ids), "groups": sorted(principal.groups)},
            ).fetchall()
        by_id = {int(r[0]): SearchHit(int(r[0]), str(r[1]), str(r[2]), str(r[3]), str(r[4]), 0.0, ()) for r in rows}
        return [by_id[i] for i in dict.fromkeys(chunk_ids) if i in by_id]

    def visible_entities(self, entity_ids: Sequence[int], principal: Principal) -> list[int]:
        with self._db.transaction() as connection:
            rows = connection.execute(
                sql.SQL(
                    "SELECT DISTINCT e.entity_id FROM evidence e JOIN chunk c ON c.id = e.chunk_id "
                    "JOIN document d ON d.id = c.document_id WHERE e.entity_id = ANY(%(ids)s) AND {visible}"
                ).format(visible=VISIBLE),
                {"ids": list(entity_ids), "groups": sorted(principal.groups)},
            ).fetchall()
        visible = {int(r[0]) for r in rows}
        return [i for i in dict.fromkeys(entity_ids) if i in visible]

    def visible_relations(self, relation_ids: Sequence[int], principal: Principal) -> list[RelationView]:
        with self._db.transaction() as connection:
            rows = connection.execute(
                sql.SQL(
                    "SELECT r.id, r.relation_iri, r.subject_id, r.object_id, "
                    "array_agg(DISTINCT e.chunk_id ORDER BY e.chunk_id), r.valid_from, r.valid_to "
                    "FROM relation r JOIN evidence e ON e.relation_id = r.id JOIN chunk c ON c.id = e.chunk_id "
                    "JOIN document d ON d.id = c.document_id WHERE r.id = ANY(%(ids)s) AND {visible} GROUP BY r.id"
                ).format(visible=VISIBLE),
                {"ids": list(relation_ids), "groups": sorted(principal.groups)},
            ).fetchall()
        by_id = {
            int(r[0]): RelationView(int(r[0]), str(r[1]), int(r[2]), int(r[3]), tuple(int(c) for c in r[4]), r[5], r[6])
            for r in rows
        }
        return [by_id[i] for i in dict.fromkeys(relation_ids) if i in by_id]

    # --- EntityResolutionStore --------------------------------------------------------------------------------

    _NOT_PROPOSED = (
        "a.class_iri = b.class_iri AND b.id < a.id "
        "AND NOT (a.concept_iri IS NOT NULL AND b.concept_iri IS NOT NULL AND a.concept_iri <> b.concept_iri) "
        "AND NOT EXISTS (SELECT 1 FROM entity_merge_candidate c WHERE c.entity_id = a.id AND c.target_id = b.id)"
    )

    def similar_entity_names(self, min_similarity: float, limit: int) -> list[tuple[int, int, float]]:
        with self._db.transaction() as connection:
            # `%` uses the trigram index; the threshold is per transaction.
            connection.execute("SELECT set_config('pg_trgm.similarity_threshold', %s, true)", (str(min_similarity),))
            rows = connection.execute(
                sql.SQL(
                    "SELECT a.id, b.id, similarity(a.normalized, b.normalized) AS score FROM entity a "
                    "JOIN entity b ON a.normalized %% b.normalized AND {not_proposed} "
                    "ORDER BY score DESC, a.id LIMIT %s"
                ).format(not_proposed=sql.SQL(self._NOT_PROPOSED)),
                (limit,),
            ).fetchall()
        return [(int(r[0]), int(r[1]), float(r[2])) for r in rows]

    def similar_entity_vectors(
        self, space: EmbeddingSpace, min_similarity: float, limit: int
    ) -> list[tuple[int, int, float]]:
        with self._db.transaction() as connection:
            space_id = self._space_id(connection, space)
            rows = connection.execute(
                sql.SQL(
                    "SELECT a.id, b.id, n.score FROM entity_embedding ea JOIN entity a ON a.id = ea.entity_id "
                    "CROSS JOIN LATERAL (SELECT eb.entity_id, "
                    "1 - (eb.embedding::halfvec({dims}) <=> ea.embedding::halfvec({dims})) AS score "
                    "FROM entity_embedding eb JOIN entity x ON x.id = eb.entity_id "
                    "WHERE eb.space_id = ea.space_id AND x.class_iri = a.class_iri AND eb.entity_id < a.id "
                    "ORDER BY eb.embedding::halfvec({dims}) <=> ea.embedding::halfvec({dims}) LIMIT 1) n "
                    "JOIN entity b ON b.id = n.entity_id "
                    "WHERE ea.space_id = %(space)s AND n.score >= %(min)s AND {not_proposed} "
                    "ORDER BY n.score DESC, a.id LIMIT %(limit)s"
                ).format(dims=sql.Literal(space.dimensions), not_proposed=sql.SQL(self._NOT_PROPOSED)),
                {"space": space_id, "min": min_similarity, "limit": limit},
            ).fetchall()
        return [(int(r[0]), int(r[1]), float(r[2])) for r in rows]

    def add_merge_candidates(self, candidates: Sequence[tuple[int, int, float, str]]) -> int:
        added = 0
        with self._db.transaction() as connection:
            for entity_id, target_id, score, reason in candidates:
                row = connection.execute(
                    "INSERT INTO entity_merge_candidate (entity_id, target_id, score, reason) "
                    "VALUES (%s, %s, %s, %s) ON CONFLICT (entity_id, target_id) DO NOTHING RETURNING id",
                    (entity_id, target_id, score, reason),
                ).fetchone()
                added += row is not None
        return added

    _CANDIDATES = (
        "SELECT c.id, a.id, a.name, a.class_iri, a.concept_iri, b.id, b.name, b.class_iri, b.concept_iri, "
        "c.score, c.reason, c.status FROM entity_merge_candidate c "
        "JOIN entity a ON a.id = c.entity_id JOIN entity b ON b.id = c.target_id"
    )

    @staticmethod
    def _candidate(r: tuple[object, ...]) -> MergeCandidate:
        entity = EntityView(int(str(r[1])), str(r[2]), str(r[3]), None if r[4] is None else str(r[4]))
        target = EntityView(int(str(r[5])), str(r[6]), str(r[7]), None if r[8] is None else str(r[8]))
        return MergeCandidate(int(str(r[0])), entity, target, float(str(r[9])), str(r[10]), str(r[11]))

    def merge_candidates(self, status: str, limit: int, offset: int = 0) -> list[MergeCandidate]:
        with self._db.transaction() as connection:
            rows = connection.execute(
                sql.SQL("{base} WHERE c.status = %s ORDER BY c.score DESC, c.id LIMIT %s OFFSET %s").format(
                    base=sql.SQL(self._CANDIDATES)
                ),
                (status, limit, offset),
            ).fetchall()
        return [self._candidate(r) for r in rows]

    def merge_candidate(self, candidate_id: int) -> MergeCandidate | None:
        with self._db.transaction() as connection:
            row = connection.execute(
                sql.SQL("{base} WHERE c.id = %s").format(base=sql.SQL(self._CANDIDATES)), (candidate_id,)
            ).fetchone()
        return None if row is None else self._candidate(row)

    def reject_merge_candidate(self, candidate_id: int, decided_by: str) -> bool:
        with self._db.transaction() as connection:
            row = connection.execute(
                "UPDATE entity_merge_candidate SET status = 'rejected', decided_by = %s, decided_at = now() "
                "WHERE id = %s AND status = 'open' RETURNING id",
                (decided_by, candidate_id),
            ).fetchone()
        return row is not None

    def merge_entities(
        self, entity_id: int, target_id: int, decided_by: str, *, across_classes: bool = False
    ) -> MergeOutcome:
        with self._db.transaction() as connection:
            rows = connection.execute(
                "SELECT id, name, normalized, class_iri, concept_iri, tenant_id FROM entity "
                "WHERE id = ANY(%s) ORDER BY id FOR UPDATE",
                ([entity_id, target_id],),
            ).fetchall()
            found = {int(r[0]): r for r in rows}
            if entity_id not in found or target_id not in found:
                raise KeyError(f"unknown entity {entity_id if entity_id not in found else target_id}")
            merged, target = found[entity_id], found[target_id]
            if merged[5] != target[5]:
                raise ValueError("entities of different tenants cannot be merged")
            if merged[3] != target[3] and not across_classes:
                raise ValueError(f"entities of different classes cannot be merged: {merged[3]} / {target[3]}")
            if merged[4] and target[4] and merged[4] != target[4]:
                raise ValueError("entities tied to different concepts cannot be merged")
            moved: list[int] = []
            removed: list[int] = []
            relations = connection.execute(
                "SELECT id, relation_iri, subject_id, object_id FROM relation "
                "WHERE subject_id = %(e)s OR object_id = %(e)s",
                {"e": entity_id},
            ).fetchall()
            for relation_id, relation_iri, subject_id, object_id in relations:
                subject = target_id if subject_id == entity_id else int(subject_id)
                obj = target_id if object_id == entity_id else int(object_id)
                existing = connection.execute(
                    "SELECT id FROM relation WHERE relation_iri = %s AND subject_id = %s AND object_id = %s",
                    (relation_iri, subject, obj),
                ).fetchone()
                if subject == obj or existing:
                    if existing:
                        connection.execute(
                            "INSERT INTO evidence (chunk_id, extractor, relation_id, tenant_id) "
                            "SELECT chunk_id, extractor, %s, tenant_id FROM evidence WHERE relation_id = %s "
                            "ON CONFLICT DO NOTHING",
                            (int(existing[0]), relation_id),
                        )
                    connection.execute("DELETE FROM relation WHERE id = %s", (relation_id,))
                    removed.append(int(relation_id))
                else:
                    connection.execute(
                        "UPDATE relation SET subject_id = %s, object_id = %s WHERE id = %s",
                        (subject, obj, relation_id),
                    )
                    moved.append(int(relation_id))
            connection.execute(
                "INSERT INTO evidence (chunk_id, extractor, entity_id, tenant_id) "
                "SELECT chunk_id, extractor, %s, tenant_id FROM evidence WHERE entity_id = %s ON CONFLICT DO NOTHING",
                (target_id, entity_id),
            )
            connection.execute("UPDATE entity_alias SET entity_id = %s WHERE entity_id = %s", (target_id, entity_id))
            connection.execute("DELETE FROM entity WHERE id = %s", (entity_id,))
            connection.execute(
                "INSERT INTO entity_alias (entity_id, class_iri, name, normalized, tenant_id) "
                "VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (tenant_id, class_iri, normalized) DO UPDATE SET entity_id = EXCLUDED.entity_id",
                (target_id, target[3], merged[1], merged[2], target[5]),
            )
            if merged[4] and not target[4]:
                connection.execute("UPDATE entity SET concept_iri = %s WHERE id = %s", (merged[4], target_id))
            connection.execute(
                "INSERT INTO entity_merge_log (merged_id, merged_name, target_id, target_name, class_iri, "
                "moved_relations, collapsed_relations, decided_by, tenant_id) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    entity_id,
                    merged[1],
                    target_id,
                    target[1],
                    target[3],
                    len(moved),
                    len(removed),
                    decided_by,
                    target[5],
                ),
            )
        return MergeOutcome(tuple(moved), tuple(removed))

    # --- CurationStore ----------------------------------------------------------------------------------------

    @staticmethod
    def _rejected(r: tuple[object, ...]) -> RejectedFact:
        fact = r[4] if isinstance(r[4], dict) else {}
        return RejectedFact(int(str(r[0])), int(str(r[1])), str(r[2]), str(r[3]), extraction_from_json(fact), str(r[5]))

    def rejected_facts(self, status: str, limit: int, offset: int = 0) -> list[RejectedFact]:
        with self._db.transaction() as connection:
            rows = connection.execute(
                "SELECT id, chunk_id, item, reason, fact, status FROM rejected_fact WHERE status = %s "
                "ORDER BY created_at, id LIMIT %s OFFSET %s",
                (status, limit, offset),
            ).fetchall()
        return [self._rejected(r) for r in rows]

    def rejected_fact(self, fact_id: int) -> RejectedFact | None:
        with self._db.transaction() as connection:
            row = connection.execute(
                "SELECT id, chunk_id, item, reason, fact, status FROM rejected_fact WHERE id = %s", (fact_id,)
            ).fetchone()
        return None if row is None else self._rejected(row)

    def decide_rejected_fact(self, fact_id: int, status: str, curator: str) -> bool:
        with self._db.transaction() as connection:
            row = connection.execute(
                "UPDATE rejected_fact SET status = %s, decided_by = %s, reviewed_at = now() "
                "WHERE id = %s AND status = 'open' RETURNING id",
                (status, curator, fact_id),
            ).fetchone()
        return row is not None

    def log_curation(self, curator: str, action: str, target: str, detail: Mapping[str, Any]) -> None:
        with self._db.transaction() as connection:
            connection.execute(
                "INSERT INTO curation_log (curator, action, target, detail) VALUES (%s, %s, %s, %s)",
                (curator, action, target, json.dumps(dict(detail))),
            )

    # --- OntologyStore ----------------------------------------------------------------------------------------

    def latest_snapshot(self) -> OntologySnapshot | None:
        with self._db.transaction() as connection:
            row = connection.execute(
                "SELECT fingerprint, classes, relations FROM ontology_snapshot ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        return OntologySnapshot(str(row[0]), frozenset(str(c) for c in row[1]), frozenset(str(r) for r in row[2]))

    def save_snapshot(self, snapshot: OntologySnapshot) -> None:
        with self._db.transaction() as connection:
            connection.execute(
                "INSERT INTO ontology_snapshot (fingerprint, classes, relations) VALUES (%s, %s, %s)",
                (snapshot.fingerprint, sorted(snapshot.classes), sorted(snapshot.relations)),
            )

    def count_facts(self, type_iris: Sequence[str]) -> dict[str, int]:
        with self._db.transaction() as connection:
            rows = connection.execute(
                "SELECT class_iri, count(*) FROM entity WHERE class_iri = ANY(%(t)s) GROUP BY class_iri "
                "UNION ALL SELECT relation_iri, count(*) FROM relation WHERE relation_iri = ANY(%(t)s) "
                "GROUP BY relation_iri",
                {"t": list(type_iris)},
            ).fetchall()
        return {str(r[0]): int(r[1]) for r in rows}

    def rename_class(self, old: str, new: str) -> list[tuple[int, int]]:
        with self._db.transaction() as connection:
            collisions = connection.execute(
                "SELECT a.id, b.id FROM entity a JOIN entity b ON b.class_iri = %s AND b.normalized = a.normalized "
                "AND b.tenant_id = a.tenant_id WHERE a.class_iri = %s",
                (new, old),
            ).fetchall()
            connection.execute(
                "UPDATE entity a SET class_iri = %s WHERE a.class_iri = %s AND NOT EXISTS "
                "(SELECT 1 FROM entity b WHERE b.class_iri = %s AND b.normalized = a.normalized "
                "AND b.tenant_id = a.tenant_id)",
                (new, old, new),
            )
            connection.execute("UPDATE entity_alias SET class_iri = %s WHERE class_iri = %s", (new, old))
        return [(int(r[0]), int(r[1])) for r in collisions]

    def rename_relation(self, old: str, new: str) -> None:
        with self._db.transaction() as connection:
            duplicates = connection.execute(
                "SELECT a.id, b.id FROM relation a JOIN relation b ON b.relation_iri = %s "
                "AND b.tenant_id = a.tenant_id AND b.subject_id = a.subject_id AND b.object_id = a.object_id "
                "WHERE a.relation_iri = %s",
                (new, old),
            ).fetchall()
            for old_id, existing_id in duplicates:
                connection.execute(
                    "INSERT INTO evidence (chunk_id, extractor, relation_id, tenant_id) "
                    "SELECT chunk_id, extractor, %s, tenant_id FROM evidence WHERE relation_id = %s "
                    "ON CONFLICT DO NOTHING",
                    (existing_id, old_id),
                )
                connection.execute("DELETE FROM relation WHERE id = %s", (old_id,))
            connection.execute("UPDATE relation SET relation_iri = %s WHERE relation_iri = %s", (new, old))

    def retire_types(self, class_iris: Sequence[str], relation_iris: Sequence[str], reason: str) -> list[int]:
        chunks: set[int] = set()
        with self._db.transaction() as connection:
            relations = connection.execute(
                "SELECT r.id, r.relation_iri, s.name, s.class_iri, o.name, o.class_iri, "
                "array_agg(DISTINCT ev.chunk_id) FILTER (WHERE ev.chunk_id IS NOT NULL) "
                "FROM relation r JOIN entity s ON s.id = r.subject_id JOIN entity o ON o.id = r.object_id "
                "LEFT JOIN evidence ev ON ev.relation_id = r.id "
                "WHERE r.relation_iri = ANY(%(r)s) OR s.class_iri = ANY(%(c)s) OR o.class_iri = ANY(%(c)s) "
                "GROUP BY r.id, s.id, o.id",
                {"r": list(relation_iris), "c": list(class_iris)},
            ).fetchall()
            entities = connection.execute(
                "SELECT e.id, e.name, e.class_iri, "
                "array_agg(DISTINCT ev.chunk_id) FILTER (WHERE ev.chunk_id IS NOT NULL) "
                "FROM entity e LEFT JOIN evidence ev ON ev.entity_id = e.id "
                "WHERE e.class_iri = ANY(%s) GROUP BY e.id",
                (list(class_iris),),
            ).fetchall()
            rejected: list[tuple[int, str, str, str]] = []
            for _, relation_iri, s_name, s_class, o_name, o_class, proving in relations:
                fact = Extraction(
                    (ExtractedEntity(s_name, s_class), ExtractedEntity(o_name, o_class)),
                    (ExtractedRelation(s_name, relation_iri, o_name),),
                )
                for chunk_id in proving or []:
                    rejected.append(
                        (
                            int(chunk_id),
                            f"relation {s_name!r} {local_name(relation_iri)} {o_name!r}",
                            reason,
                            json.dumps(extraction_json(fact)),
                        )
                    )
            for _, name, class_iri, proving in entities:
                fact = Extraction((ExtractedEntity(name, class_iri),))
                for chunk_id in proving or []:
                    rejected.append((int(chunk_id), f"entity {name!r}", reason, json.dumps(extraction_json(fact))))
            with connection.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO rejected_fact (chunk_id, extractor, item, reason, fact, tenant_id) "
                    "SELECT %s, %s, %s, %s, %s, tenant_id FROM chunk WHERE id = %s",
                    [
                        (chunk_id, "ontology-migrate", item, why, fact, chunk_id)
                        for chunk_id, item, why, fact in rejected
                    ],
                )
            chunks = {chunk_id for chunk_id, *_ in rejected}
            connection.execute("DELETE FROM relation WHERE id = ANY(%s)", ([int(r[0]) for r in relations],))
            connection.execute("DELETE FROM entity WHERE id = ANY(%s)", ([int(e[0]) for e in entities],))
        return sorted(chunks)

    def forget_extractions(self, chunk_ids: Sequence[int]) -> None:
        with self._db.transaction() as connection:
            connection.execute("DELETE FROM extraction_run WHERE chunk_id = ANY(%s)", (list(chunk_ids),))

    # --- CommunityStore ---------------------------------------------------------------------------------------

    def evidence_chunks(self, relation_ids: Sequence[int]) -> dict[int, tuple[int, ...]]:
        with self._db.transaction() as connection:
            rows = connection.execute(
                "SELECT relation_id, array_agg(DISTINCT chunk_id ORDER BY chunk_id) FROM evidence "
                "WHERE relation_id = ANY(%s) GROUP BY relation_id",
                (list(relation_ids),),
            ).fetchall()
        return {int(r[0]): tuple(int(c) for c in r[1]) for r in rows}

    def has_community(self, level: int, key: str) -> bool:
        with self._db.transaction() as connection:
            row = connection.execute("SELECT 1 FROM community WHERE level = %s AND key = %s", (level, key)).fetchone()
        return row is not None

    def save_community(self, community: Community) -> None:
        with self._db.transaction() as connection:
            connection.execute(
                "INSERT INTO community (level, key, title, summary, entity_ids, relation_ids, proofs) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (tenant_id, level, key) DO NOTHING",
                (
                    community.level,
                    community.key,
                    community.title,
                    community.summary,
                    list(community.entity_ids),
                    list(community.relation_ids),
                    json.dumps([list(p) for p in community.proofs]),
                ),
            )

    def delete_communities_except(self, level: int, keys: Sequence[str]) -> None:
        with self._db.transaction() as connection:
            connection.execute("DELETE FROM community WHERE level = %s AND NOT key = ANY(%s)", (level, list(keys)))

    def communities(self, level: int) -> list[Community]:
        with self._db.transaction() as connection:
            rows = connection.execute(
                "SELECT id, level, key, title, summary, entity_ids, relation_ids, proofs FROM community "
                "WHERE level = %s ORDER BY id",
                (level,),
            ).fetchall()
        return [
            Community(
                int(r[0]),
                int(r[1]),
                str(r[2]),
                str(r[3]),
                str(r[4]),
                tuple(int(i) for i in r[5]),
                tuple(int(i) for i in r[6]),
                tuple(tuple(int(c) for c in proof) for proof in r[7]),
            )
            for r in rows
        ]

    # --- RateLimiter, AuditLog ----------------------------------------------------------------------------------

    def acquire(self, subject: str, bucket: str, capacity: int, per_second: float) -> float:
        with self._db.transaction() as connection:
            row = connection.execute(
                "SELECT tokens, extract(epoch FROM now() - updated_at) FROM rate_bucket "
                "WHERE subject = %s AND bucket = %s FOR UPDATE",
                (subject, bucket),
            ).fetchone()
            tokens = (
                float(capacity) if row is None else min(float(capacity), float(row[0]) + float(row[1]) * per_second)
            )
            allowed = tokens >= 1
            connection.execute(
                "INSERT INTO rate_bucket (subject, bucket, tokens, updated_at) VALUES (%s, %s, %s, now()) "
                "ON CONFLICT (subject, bucket) DO UPDATE SET tokens = EXCLUDED.tokens, updated_at = now()",
                (subject, bucket, tokens - 1 if allowed else tokens),
            )
        return 0.0 if allowed else (1 - tokens) / per_second

    def record(self, subject: str, action: str, target: str, query_hash: str | None, query: str | None) -> None:
        with self._db.transaction() as connection:
            connection.execute(
                "INSERT INTO audit_event (subject, action, target, query_hash, query) VALUES (%s, %s, %s, %s, %s)",
                (subject, action, target, query_hash, query),
            )

    def audit_events(self, subject: str, limit: int = 50) -> list[tuple[str, str, str | None, str | None]]:
        """(action, target, query_hash, query) of a subject, newest first (operations, tests)."""
        with self._db.transaction() as connection:
            rows = connection.execute(
                "SELECT action, target, query_hash, query FROM audit_event WHERE subject = %s "
                "ORDER BY id DESC LIMIT %s",
                (subject, limit),
            ).fetchall()
        return [(str(r[0]), str(r[1]), r[2], r[3]) for r in rows]

    def prune(self, older_than_days: int) -> int:
        with self._db.transaction() as connection:
            cursor = connection.execute(
                "DELETE FROM audit_event WHERE at < now() - make_interval(days => %s)", (older_than_days,)
            )
            return cursor.rowcount
