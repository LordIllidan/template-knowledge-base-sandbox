"""Apache AGE projection of the knowledge graph: vertices `Entity {key}` and edges `Relation {key, type}`,
keyed by the ids of the entity and relation tables. Cypher values are always passed as the parameter map
(never formatted into the query); only the hop count, a validated int, is part of the query text."""

import json
import re
from collections.abc import Sequence
from typing import Any

from psycopg import Connection, sql
from psycopg.rows import TupleRow

from kb.application.tenancy import ALL_TENANTS, tenant_scope
from kb.domain.model import RelationView
from kb.infrastructure.db import GRAPH, Database
from kb.infrastructure.postgres import PostgresStore

MAX_HOPS = 4
_AGTYPE_SUFFIX = re.compile(r"::(vertex|edge|path|numeric)")


def _hops(value: int) -> int:
    if not 1 <= value <= MAX_HOPS:
        raise ValueError(f"hops must be between 1 and {MAX_HOPS}")
    return value


def _agtype(value: object) -> Any:
    """agtype text -> Python (AGE prints JSON with ::vertex/::edge annotations)."""
    return json.loads(_AGTYPE_SUFFIX.sub("", str(value)))


def _repair_restored_catalog(connection: Connection[TupleRow]) -> None:
    """AGE identifies a graph by the oid of its schema (ag_graph.graphid, ag_label.graph). `pg_restore` creates
    the schema with a new oid but restores the catalog rows with the old one ("graph with oid ... does not
    exist"). Point the rows at the restored schema; a no-op (and no catalog write) on a healthy database."""
    stale = connection.execute(
        "SELECT graphid, namespace::oid FROM ag_catalog.ag_graph WHERE name = %s AND graphid <> namespace::oid",
        (GRAPH,),
    ).fetchone()
    if stale is None:
        return
    # One statement: ag_label.graph references ag_graph.graphid and the key check runs at its end.
    connection.execute(
        "WITH graph AS (UPDATE ag_catalog.ag_graph SET graphid = %(new)s WHERE graphid = %(old)s) "
        "UPDATE ag_catalog.ag_label SET graph = %(new)s WHERE graph = %(old)s",
        {"old": stale[0], "new": stale[1]},
    )


class AgeGraphIndex:
    def __init__(self, database: Database, store: PostgresStore) -> None:
        self._db = database
        self._store = store

    def _cypher(
        self, connection: Connection[TupleRow], query: str, params: dict[str, Any], columns: int = 1
    ) -> list[tuple[Any, ...]]:
        # AGE accepts only a dollar-quoted query. Queries are constants of this module (plus a validated hop
        # count); values travel in the parameter map, so nothing user-supplied is inside the quotes.
        if "$$" in query:
            raise ValueError("cypher query must not contain $$")
        statement = sql.SQL("SELECT * FROM ag_catalog.cypher({graph}, $$ {query} $$, %s) AS ({columns})").format(
            graph=sql.Literal(GRAPH),
            query=sql.SQL(query),  # module constants, see above
            columns=sql.SQL(", ").join(
                sql.SQL("{} ag_catalog.agtype").format(sql.Identifier(f"c{i}")) for i in range(columns)
            ),
        )
        return connection.execute(statement, (json.dumps(params),)).fetchall()

    def upsert(self, entity_ids: Sequence[int], relations: Sequence[RelationView]) -> None:
        keys = sorted({*entity_ids, *(r.subject_id for r in relations), *(r.object_id for r in relations)})
        with self._db.transaction() as connection:
            if keys:
                self._cypher(connection, "UNWIND $keys AS k MERGE (e:Entity {key: k}) RETURN count(e)", {"keys": keys})
            for relation in relations:
                self._cypher(
                    connection,
                    "MATCH (a:Entity {key: $s}), (b:Entity {key: $o}) "
                    "MERGE (a)-[r:Relation {key: $key}]->(b) SET r.type = $type, r.valid_from = $from, "
                    "r.valid_to = $to RETURN r.key",
                    {
                        "s": relation.subject_id,
                        "o": relation.object_id,
                        "key": relation.id,
                        "type": relation.relation_iri,
                        "from": relation.valid_from.isoformat() if relation.valid_from else None,
                        "to": relation.valid_to.isoformat() if relation.valid_to else None,
                    },
                )

    def delete(self, relation_ids: Sequence[int], entity_ids: Sequence[int]) -> None:
        if not relation_ids and not entity_ids:
            return
        with self._db.transaction() as connection:
            if relation_ids:
                self._cypher(
                    connection,
                    "MATCH ()-[r:Relation]->() WHERE r.key IN $keys DELETE r RETURN count(*)",
                    {"keys": list(relation_ids)},
                )
            if entity_ids:
                self._cypher(
                    connection,
                    "MATCH (e:Entity) WHERE e.key IN $keys DETACH DELETE e RETURN count(*)",
                    {"keys": list(entity_ids)},
                )

    def neighbourhood(self, seed_ids: Sequence[int], hops: int, relation_iris: Sequence[str]) -> list[int]:
        if not seed_ids:
            return []
        type_filter = "AND size([x IN relationships(p) WHERE NOT x.type IN $types]) = 0 " if relation_iris else ""
        query = (
            f"MATCH p = (s:Entity)-[:Relation*1..{_hops(hops)}]-(t:Entity) WHERE s.key IN $seeds {type_filter}"
            "RETURN [x IN relationships(p) | x.key]"
        )
        with self._db.transaction() as connection:
            rows = self._cypher(connection, query, {"seeds": list(seed_ids), "types": list(relation_iris)})
        ordered: dict[int, None] = {}
        for row in sorted(rows, key=lambda r: len(_agtype(r[0]))):
            for key in _agtype(row[0]):
                ordered.setdefault(int(key))
        return list(ordered)

    def paths(self, from_id: int, to_id: int, max_hops: int, limit: int) -> list[list[int]]:
        query = (
            f"MATCH p = (a:Entity {{key: $a}})-[:Relation*1..{_hops(max_hops)}]-(b:Entity {{key: $b}}) "
            "RETURN [x IN relationships(p) | x.key] LIMIT $limit"
        )
        with self._db.transaction() as connection:
            rows = self._cypher(connection, query, {"a": from_id, "b": to_id, "limit": limit})
        return [[int(k) for k in _agtype(row[0])] for row in rows]

    def rebuild(self) -> int:
        """Recreate the projection from the tables of every tenant (after a restore or if the graph drifted)."""
        with tenant_scope(ALL_TENANTS):
            return self._rebuild()

    def _rebuild(self) -> int:
        with self._db.transaction() as connection:
            _repair_restored_catalog(connection)
            self._cypher(connection, "MATCH (e:Entity) DETACH DELETE e RETURN count(*)", {})
        relations = self._store.all_relations()
        self.upsert(self._store.all_entity_ids(), relations)
        return len(relations)
