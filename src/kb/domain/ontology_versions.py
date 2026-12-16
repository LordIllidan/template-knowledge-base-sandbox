"""Ontology versions: a namespace-independent fingerprint of the ontology's structure, snapshots of what the
stored facts were extracted with, and the difference between a snapshot and the current ontology (added,
removed and renamed types). Labels and definitions are not structure: editing them changes no fingerprint."""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field

from kb.domain.ontology import Ontology, local_name


def fingerprint(ontology: Ontology) -> str:
    """sha256 (first 16 hex) of classes, hierarchy, relations, concepts-to-class and replacements by local
    name: the same for every rendered namespace, different whenever extraction or the graph could change."""
    structure = {
        "classes": sorted(
            [local_name(c.iri), sorted(local_name(p) for p in c.parents)] for c in ontology.classes.values()
        ),
        "relations": sorted(
            [
                local_name(r.iri),
                local_name(r.domain),
                local_name(r.range),
                r.symmetric,
                r.transitive,
                local_name(r.inverse) if r.inverse else "",
                r.temporal,
            ]
            for r in ontology.relations.values()
        ),
        "concepts": sorted(
            [local_name(c.iri), local_name(c.class_iri) if c.class_iri else ""] for c in ontology.concepts.values()
        ),
        "replaced": sorted([local_name(old), local_name(new)] for old, new in ontology.replaced_by.items()),
    }
    return hashlib.sha256(json.dumps(structure, sort_keys=True).encode()).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class OntologySnapshot:
    fingerprint: str
    classes: frozenset[str]
    relations: frozenset[str]

    @classmethod
    def of(cls, ontology: Ontology) -> "OntologySnapshot":
        return cls(fingerprint(ontology), frozenset(ontology.classes), frozenset(ontology.relations))


@dataclass(frozen=True, slots=True)
class OntologyDiff:
    added_classes: tuple[str, ...] = ()
    removed_classes: tuple[str, ...] = ()
    renamed_classes: Mapping[str, str] = field(default_factory=dict[str, str])
    added_relations: tuple[str, ...] = ()
    removed_relations: tuple[str, ...] = ()
    renamed_relations: Mapping[str, str] = field(default_factory=dict[str, str])

    @property
    def empty(self) -> bool:
        return not (
            self.added_classes
            or self.removed_classes
            or self.renamed_classes
            or self.added_relations
            or self.removed_relations
            or self.renamed_relations
        )


def diff(snapshot: OntologySnapshot, ontology: Ontology) -> OntologyDiff:
    """What changed since `snapshot`. A type that disappeared is renamed when the ontology marks it
    `owl:deprecated` with `dcterms:isReplacedBy` (its facts move to the replacement), removed otherwise."""

    def split(
        old: frozenset[str], new: Mapping[str, object]
    ) -> tuple[tuple[str, ...], tuple[str, ...], dict[str, str]]:
        gone = sorted(old - set(new))
        renamed = {iri: ontology.replaced_by[iri] for iri in gone if ontology.replaced_by.get(iri) in new}
        return tuple(sorted(set(new) - old)), tuple(i for i in gone if i not in renamed), renamed

    added_c, removed_c, renamed_c = split(snapshot.classes, ontology.classes)
    added_r, removed_r, renamed_r = split(snapshot.relations, ontology.relations)
    return OntologyDiff(added_c, removed_c, renamed_c, added_r, removed_r, renamed_r)
