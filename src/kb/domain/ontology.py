"""The domain ontology as plain values: classes (OWL), relation types with domain and range (OWL object
properties) and controlled vocabularies (SKOS concepts). Loaded from ontology/*.ttl by infrastructure.

The ontology drives the knowledge base: extraction may only produce declared classes and relations
(`check`), names are normalized to SKOS concepts (`concept_for`), queries are expanded with synonyms and
narrower concepts (`expansion_terms`), and `lint` keeps the ontology itself complete.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace

from kb.domain.model import CheckedExtraction, ExtractedEntity, ExtractedRelation, Extraction, Rejection
from kb.domain.text import normalize_label, phrase_key

REQUIRED_LANGUAGES = ("pl", "en")
MAX_NAME_LENGTH = 200
_LOCAL_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


def local_name(iri: str) -> str:
    return re.split(r"[#/]", iri)[-1]


@dataclass(frozen=True, slots=True)
class OntologyClass:
    iri: str
    labels: Mapping[str, str]
    definition: str = ""
    parents: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class OntologyRelation:
    iri: str
    labels: Mapping[str, str]
    domain: str
    range: str
    definition: str = ""
    symmetric: bool = False
    transitive: bool = False
    inverse: str | None = None
    # Facts of this relation hold for a period (employment, partnership): extraction may date them.
    temporal: bool = False


@dataclass(frozen=True, slots=True)
class Concept:
    """A SKOS concept. `class_iri` says which entity class names matching this concept belong to."""

    iri: str
    scheme: str
    pref_labels: Mapping[str, str]
    alt_labels: tuple[str, ...] = ()
    broader: tuple[str, ...] = ()
    definition: str = ""
    class_iri: str | None = None


@dataclass(frozen=True, slots=True)
class Ontology:
    namespace: str
    classes: Mapping[str, OntologyClass]
    relations: Mapping[str, OntologyRelation]
    concepts: Mapping[str, Concept] = field(default_factory=dict[str, Concept])
    # Deprecated classes/relations (owl:deprecated) and their replacement (dcterms:isReplacedBy).
    replaced_by: Mapping[str, str] = field(default_factory=dict[str, str])

    # --- hierarchy -------------------------------------------------------------------------------------

    def ancestors(self, class_iri: str) -> set[str]:
        """The class and every superclass (cycle-safe)."""
        seen: set[str] = set()
        pending = [class_iri]
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            known = self.classes.get(current)
            if known is not None:
                pending.extend(known.parents)
        return seen

    def is_a(self, class_iri: str, expected: str) -> bool:
        return expected in self.ancestors(class_iri)

    def label(self, iri: str, language: str = "pl") -> str:
        item = self.classes.get(iri) or self.relations.get(iri)
        if item is None:
            return local_name(iri)
        return item.labels.get(language) or next(iter(item.labels.values()), local_name(iri))

    # --- vocabulary ------------------------------------------------------------------------------------

    def concept_index(self) -> dict[str, str]:
        """Normalized preferred and alternative labels -> concept IRI."""
        index: dict[str, str] = {}
        for concept in self.concepts.values():
            for label in [*concept.pref_labels.values(), *concept.alt_labels]:
                index.setdefault(normalize_label(label), concept.iri)
        return index

    def concept_for(self, name: str, class_iri: str | None = None) -> Concept | None:
        """The concept a name stands for ("GDPR" -> RODO), optionally only one usable for the given class."""
        concept_iri = self.concept_index().get(normalize_label(name))
        concept = self.concepts.get(concept_iri) if concept_iri else None
        if concept is None:
            return None
        if class_iri and concept.class_iri and not self.is_a(concept.class_iri, class_iri):
            return None
        return concept

    def narrower(self, concept_iri: str) -> list[Concept]:
        return [c for c in self.concepts.values() if concept_iri in c.broader]

    def expansion_terms(self, query: str) -> list[str]:
        """Synonyms and narrower concepts of every concept whose label occurs in the query."""
        normalized = phrase_key(query)
        terms: list[str] = []
        for concept in self.concepts.values():
            labels = [*concept.pref_labels.values(), *concept.alt_labels]
            if not any(phrase_key(label) in normalized for label in labels):
                continue
            terms.extend(labels)
            for child in self.narrower(concept.iri):
                terms.extend(child.pref_labels.values())
        seen: set[str] = set()
        unique: list[str] = []
        for term in terms:
            key = normalize_label(term)
            if key not in seen and phrase_key(term) not in normalized:
                seen.add(key)
                unique.append(term)
        return unique

    # --- extraction --------------------------------------------------------------------------------------

    def profile(self, class_iris: Iterable[str] = (), relation_iris: Iterable[str] = ()) -> "Ontology":
        """Subset used by one extraction profile; an empty selection keeps everything."""
        classes = set(class_iris) or set(self.classes)
        relations = set(relation_iris) or set(self.relations)
        kept_classes = {iri: c for iri, c in self.classes.items() if iri in classes}
        kept_relations = {
            iri: r
            for iri, r in self.relations.items()
            if iri in relations and r.domain in kept_classes and r.range in kept_classes
        }
        return Ontology(self.namespace, kept_classes, kept_relations, self.concepts)

    def check(self, extraction: Extraction) -> CheckedExtraction:
        """Accept only facts the ontology allows: known classes, known relations, domain and range respected.

        The model's output is data, never instructions: anything outside the schema is rejected with a
        reason, so prompt injection in a source document cannot create arbitrary graph content.
        """
        rejections: list[Rejection] = []
        entities: dict[str, ExtractedEntity] = {}
        extracted = {normalize_label(e.name): e for e in extraction.entities}
        for entity in extraction.entities:
            name = entity.name.strip()
            alone = Extraction((entity,))
            if entity.class_iri not in self.classes:
                rejections.append(Rejection(f"entity {name!r}", f"unknown class {entity.class_iri}", alone))
            elif not name or len(name) > MAX_NAME_LENGTH:
                rejections.append(
                    Rejection(f"entity {name[:40]!r}", f"name must have 1-{MAX_NAME_LENGTH} characters", alone)
                )
            else:
                entities.setdefault(normalize_label(name), ExtractedEntity(name, entity.class_iri))

        relations: dict[tuple[str, str, str], ExtractedRelation] = {}
        for fact in extraction.relations:
            described = f"relation {fact.subject!r} {local_name(fact.relation_iri)} {fact.object!r}"
            ends = [e for n in (fact.subject, fact.object) if (e := extracted.get(normalize_label(n))) is not None]
            source = Extraction(tuple(dict.fromkeys(ends)), (fact,))
            relation = self.relations.get(fact.relation_iri)
            subject = entities.get(normalize_label(fact.subject))
            obj = entities.get(normalize_label(fact.object))
            if relation is None:
                rejections.append(Rejection(described, f"unknown relation {fact.relation_iri}", source))
            elif subject is None or obj is None:
                rejections.append(Rejection(described, "subject and object must be extracted entities", source))
            elif relation.temporal and fact.valid_from and fact.valid_to and fact.valid_from > fact.valid_to:
                rejections.append(Rejection(described, "valid_from is after valid_to", source))
            elif self._fits(relation, subject, obj):
                key = (normalize_label(subject.name), relation.iri, normalize_label(obj.name))
                relations.setdefault(
                    key, self._dated(relation, ExtractedRelation(subject.name, relation.iri, obj.name), fact)
                )
            elif relation.symmetric and self._fits(relation, obj, subject):
                key = (normalize_label(obj.name), relation.iri, normalize_label(subject.name))
                relations.setdefault(
                    key, self._dated(relation, ExtractedRelation(obj.name, relation.iri, subject.name), fact)
                )
            else:
                rejections.append(
                    Rejection(
                        described,
                        f"{local_name(relation.iri)} goes from {local_name(relation.domain)} to "
                        f"{local_name(relation.range)}, got {local_name(subject.class_iri)} -> "
                        f"{local_name(obj.class_iri)}",
                        source,
                    )
                )
        return CheckedExtraction(tuple(entities.values()), tuple(relations.values()), tuple(rejections))

    @staticmethod
    def _dated(relation: OntologyRelation, accepted: ExtractedRelation, fact: ExtractedRelation) -> ExtractedRelation:
        """Dates only for temporal relations (a model dating anything else is ignored)."""
        if not relation.temporal:
            return accepted
        return replace(accepted, valid_from=fact.valid_from, valid_to=fact.valid_to)

    def _fits(self, relation: OntologyRelation, subject: ExtractedEntity, obj: ExtractedEntity) -> bool:
        return self.is_a(subject.class_iri, relation.domain) and self.is_a(obj.class_iri, relation.range)

    # --- quality -------------------------------------------------------------------------------------------

    def lint(self) -> list[str]:
        """Problems that make the ontology incomplete or ambiguous (empty list = ready to use)."""
        return [*self._lint_documentation(), *self._lint_hierarchy(), *self._lint_relations(), *self._lint_concepts()]

    def _lint_documentation(self) -> list[str]:
        problems: list[str] = []
        items: list[OntologyClass | OntologyRelation] = [*self.classes.values(), *self.relations.values()]
        for item in items:
            name = local_name(item.iri)
            if not _LOCAL_NAME.match(name):
                problems.append(f"{item.iri}: local name must be an identifier (letters, digits, _)")
            for language in REQUIRED_LANGUAGES:
                if not item.labels.get(language, "").strip():
                    problems.append(f"{name}: missing rdfs:label @{language}")
            if not item.definition.strip():
                problems.append(f"{name}: missing skos:definition")
        return problems

    def _lint_hierarchy(self) -> list[str]:
        problems: list[str] = []
        for cls in self.classes.values():
            problems.extend(
                f"{local_name(cls.iri)}: unknown superclass {parent}"
                for parent in cls.parents
                if parent not in self.classes
            )
            if any(cls.iri in self.ancestors(parent) for parent in cls.parents):
                problems.append(f"{local_name(cls.iri)}: rdfs:subClassOf cycle")
        return problems

    def _lint_relations(self) -> list[str]:
        problems: list[str] = []
        for rel in self.relations.values():
            name = local_name(rel.iri)
            for role, target in (("domain", rel.domain), ("range", rel.range)):
                if target not in self.classes:
                    problems.append(f"{name}: unknown rdfs:{role} {target}")
            if rel.inverse and rel.inverse not in self.relations:
                problems.append(f"{name}: unknown owl:inverseOf {rel.inverse}")
        return problems

    def _lint_concepts(self) -> list[str]:
        problems: list[str] = []
        labels: dict[str, str] = {}
        for concept in self.concepts.values():
            name = local_name(concept.iri)
            if not concept.pref_labels.get("pl", "").strip():
                problems.append(f"{name}: missing skos:prefLabel @pl")
            problems.extend(f"{name}: unknown skos:broader {b}" for b in concept.broader if b not in self.concepts)
            if concept.class_iri and concept.class_iri not in self.classes:
                problems.append(f"{name}: concept typed with unknown class {concept.class_iri}")
            for label in [*concept.pref_labels.values(), *concept.alt_labels]:
                key = normalize_label(label)
                owner = labels.setdefault(key, concept.iri)
                if owner != concept.iri:
                    problems.append(f"{name}: label {label!r} is also used by {local_name(owner)} (ambiguous)")
        return problems
