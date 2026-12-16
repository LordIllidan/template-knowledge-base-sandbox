"""Changing the ontology under stored facts. The snapshot says what the facts were extracted with; migrating
to the current ontology renames types (owl:deprecated + dcterms:isReplacedBy), hands facts of removed types to
the curator and marks their chunks for re-extraction, rebuilds the graph projection and records the new
snapshot. Added types need no migration of existing facts (bump EXTRACTOR_VERSION to re-extract everything)."""

import logging
from dataclasses import dataclass, field

from kb.application.ports import EntityResolutionStore, GraphIndex, OntologyStore
from kb.domain.ontology import Ontology, local_name
from kb.domain.ontology_versions import OntologyDiff, OntologySnapshot, diff

log = logging.getLogger(__name__)

MIGRATOR = "ontology-migrate"


@dataclass(frozen=True, slots=True)
class OntologyStatus:
    current: OntologySnapshot
    stored: OntologySnapshot | None
    diff: OntologyDiff
    affected: dict[str, int] = field(default_factory=dict[str, int])

    @property
    def up_to_date(self) -> bool:
        return self.stored is not None and self.stored.fingerprint == self.current.fingerprint


@dataclass(frozen=True, slots=True)
class MigrationReport:
    renamed: int = 0
    merged_entities: int = 0
    retired_chunks: int = 0
    baseline: bool = False


class OntologyVersionService:
    def __init__(
        self, store: OntologyStore, resolution: EntityResolutionStore, graph: GraphIndex, ontology: Ontology
    ) -> None:
        self._store = store
        self._resolution = resolution
        self._graph = graph
        self._ontology = ontology

    def status(self) -> OntologyStatus:
        current = OntologySnapshot.of(self._ontology)
        stored = self._store.latest_snapshot()
        if stored is None:
            return OntologyStatus(current, None, OntologyDiff())
        changes = diff(stored, self._ontology)
        touched = [
            *changes.removed_classes,
            *changes.renamed_classes,
            *changes.removed_relations,
            *changes.renamed_relations,
        ]
        return OntologyStatus(current, stored, changes, self._store.count_facts(touched))

    def migrate(self) -> MigrationReport:
        status = self.status()
        if status.stored is None:
            self._store.save_snapshot(status.current)
            return MigrationReport(baseline=True)
        if status.up_to_date:
            return MigrationReport()
        changes = status.diff
        merged = 0
        for old, new in changes.renamed_classes.items():
            for entity_id, target_id in self._store.rename_class(old, new):
                self._resolution.merge_entities(entity_id, target_id, MIGRATOR, across_classes=True)
                merged += 1
        for old, new in changes.renamed_relations.items():
            self._store.rename_relation(old, new)
        removed = [local_name(i) for i in (*changes.removed_classes, *changes.removed_relations)]
        chunks = self._store.retire_types(
            changes.removed_classes, changes.removed_relations, f"type removed from the ontology: {', '.join(removed)}"
        )
        self._store.forget_extractions(chunks)
        self._graph.rebuild()
        self._store.save_snapshot(status.current)
        report = MigrationReport(len(changes.renamed_classes) + len(changes.renamed_relations), merged, len(chunks))
        log.info("ontology migrated to %s: %s", status.current.fingerprint, report)
        return report
