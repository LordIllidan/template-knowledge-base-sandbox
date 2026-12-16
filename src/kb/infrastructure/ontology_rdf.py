"""Loading the ontology from Turtle (ontology/*.ttl: OWL classes and object properties, SKOS concepts,
SHACL shapes) and validating the stored knowledge graph against the SHACL shapes."""

from collections.abc import Sequence
from pathlib import Path

from pyshacl import validate
from rdflib import OWL, RDF, RDFS, SKOS, Graph, Literal, Namespace, URIRef
from rdflib.term import Node

from kb.domain.model import EntityView, RelationView
from kb.domain.ontology import Concept, Ontology, OntologyClass, OntologyRelation

VANN = Namespace("http://purl.org/vocab/vann/")
DCTERMS = Namespace("http://purl.org/dc/terms/")
# Template annotations (not a published vocabulary): kbs:temporal true marks relations with validity periods.
KBS = Namespace("urn:kb:schema#")
SH = Namespace("http://www.w3.org/ns/shacl#")
ENTITY = "urn:kb:entity:"


def read_graph(directory: Path, *, shapes: bool = False) -> Graph:
    """All Turtle files of the ontology (shapes.ttl separately: it describes data, not the domain)."""
    graph = Graph()
    for file in sorted(directory.glob("*.ttl")):
        if (file.name == "shapes.ttl") == shapes:
            graph.parse(file, format="turtle")
    return graph


def _labels(graph: Graph, subject: Node, predicate: URIRef) -> dict[str, str]:
    labels: dict[str, str] = {}
    for value in graph.objects(subject, predicate):
        if isinstance(value, Literal):
            labels.setdefault(value.language or "", str(value))
    return labels


def _definition(graph: Graph, subject: Node) -> str:
    definitions = _labels(graph, subject, SKOS.definition)
    return definitions.get("pl") or definitions.get("en") or next(iter(definitions.values()), "")


def _iris(graph: Graph, subject: Node, predicate: URIRef) -> tuple[str, ...]:
    return tuple(sorted(str(o) for o in graph.objects(subject, predicate) if isinstance(o, URIRef)))


def _deprecated(graph: Graph, subject: Node) -> bool:
    return any(str(o).lower() == "true" for o in graph.objects(subject, OWL.deprecated))


def load_ontology(directory: Path) -> Ontology:
    """Classes, relations and concepts. Deprecated classes and relations are not extracted any more; with
    `dcterms:isReplacedBy` they are recorded as renamed (`kb ontology migrate` moves their facts)."""
    graph = read_graph(directory)
    namespace = next((str(o) for o in graph.objects(None, VANN.preferredNamespaceUri)), "")
    replaced_by = {
        str(s): str(o)
        for s, o in graph.subject_objects(DCTERMS.isReplacedBy)
        if isinstance(s, URIRef) and isinstance(o, URIRef) and _deprecated(graph, s)
    }

    classes = {
        str(s): OntologyClass(
            str(s), _labels(graph, s, RDFS.label), _definition(graph, s), _iris(graph, s, RDFS.subClassOf)
        )
        for s in graph.subjects(RDF.type, OWL.Class)
        if isinstance(s, URIRef) and not _deprecated(graph, s)
    }

    relations: dict[str, OntologyRelation] = {}
    for s in graph.subjects(RDF.type, OWL.ObjectProperty):
        if not isinstance(s, URIRef) or _deprecated(graph, s):
            continue
        domain, range_ = _iris(graph, s, RDFS.domain), _iris(graph, s, RDFS.range)
        inverse = _iris(graph, s, OWL.inverseOf)
        relations[str(s)] = OntologyRelation(
            iri=str(s),
            labels=_labels(graph, s, RDFS.label),
            domain=domain[0] if domain else "",
            range=range_[0] if range_ else "",
            definition=_definition(graph, s),
            symmetric=(s, RDF.type, OWL.SymmetricProperty) in graph,
            transitive=(s, RDF.type, OWL.TransitiveProperty) in graph,
            inverse=inverse[0] if inverse else None,
            temporal=any(str(o).lower() == "true" for o in graph.objects(s, KBS.temporal)),
        )

    concepts: dict[str, Concept] = {}
    for s in graph.subjects(RDF.type, SKOS.Concept):
        if not isinstance(s, URIRef):
            continue
        types = [t for t in _iris(graph, s, RDF.type) if t in classes]
        scheme = _iris(graph, s, SKOS.inScheme)
        concepts[str(s)] = Concept(
            iri=str(s),
            scheme=scheme[0] if scheme else "",
            pref_labels=_labels(graph, s, SKOS.prefLabel),
            alt_labels=tuple(sorted(str(o) for o in graph.objects(s, SKOS.altLabel))),
            broader=_iris(graph, s, SKOS.broader),
            definition=_definition(graph, s),
            class_iri=types[0] if types else None,
        )
    return Ontology(namespace, classes, relations, concepts, replaced_by)


def knowledge_graph(entities: Sequence[EntityView], relations: Sequence[RelationView]) -> Graph:
    """The stored facts as RDF: entity resources typed with their class, labelled with their name."""
    graph = Graph()
    for entity in entities:
        node = URIRef(f"{ENTITY}{entity.id}")
        graph.add((node, RDF.type, URIRef(entity.class_iri)))
        graph.add((node, RDFS.label, Literal(entity.name)))
        if entity.concept_iri:
            graph.add((node, SKOS.exactMatch, URIRef(entity.concept_iri)))
    for relation in relations:
        graph.add(
            (
                URIRef(f"{ENTITY}{relation.subject_id}"),
                URIRef(relation.relation_iri),
                URIRef(f"{ENTITY}{relation.object_id}"),
            )
        )
    return graph


def shacl_report(directory: Path, data: Graph) -> tuple[bool, str]:
    """Validate facts against ontology/shapes.ttl with RDFS inference over the ontology (subclasses count)."""
    conforms, _, text = validate(
        data,
        shacl_graph=read_graph(directory, shapes=True),
        ont_graph=read_graph(directory),
        inference="rdfs",
        allow_warnings=True,
    )
    return bool(conforms), str(text)
