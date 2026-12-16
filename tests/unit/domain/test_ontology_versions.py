from dataclasses import replace

from kb.domain.ontology import Ontology
from kb.domain.ontology_versions import OntologySnapshot, diff, fingerprint
from tests.unit.fakes import NS, sample_ontology


def renamed(ontology: Ontology, old: str, new: str) -> Ontology:
    """`old` (a class) deprecated and replaced by `new`."""
    classes = {iri: c for iri, c in ontology.classes.items() if iri != f"{NS}{old}"}
    classes[f"{NS}{new}"] = replace(ontology.classes[f"{NS}{old}"], iri=f"{NS}{new}")
    return Ontology(ontology.namespace, classes, ontology.relations, ontology.concepts, {f"{NS}{old}": f"{NS}{new}"})


def rebased(ontology: Ontology, namespace: str) -> Ontology:
    def move(iri: str) -> str:
        return iri.replace(NS, namespace)

    classes = {
        move(i): replace(c, iri=move(i), parents=tuple(map(move, c.parents))) for i, c in ontology.classes.items()
    }
    relations = {
        move(i): replace(r, iri=move(i), domain=move(r.domain), range=move(r.range))
        for i, r in ontology.relations.items()
    }
    return Ontology(namespace, classes, relations, ontology.concepts)


def test_fingerprint_ignores_namespace_and_labels_but_not_structure() -> None:
    ontology = sample_ontology()
    other_namespace = rebased(ontology, "https://other.example/onto/")
    relabelled = Ontology(
        ontology.namespace,
        {iri: replace(c, labels={"pl": "inna"}, definition="inna") for iri, c in ontology.classes.items()},
        ontology.relations,
        ontology.concepts,
    )

    assert fingerprint(other_namespace) == fingerprint(ontology)
    assert fingerprint(relabelled) == fingerprint(ontology)
    assert fingerprint(renamed(ontology, "Product", "Offering")) != fingerprint(ontology)


def test_diff_tells_renamed_from_removed_and_added_types() -> None:
    ontology = sample_ontology()
    snapshot = OntologySnapshot.of(ontology)
    without_regulation = Ontology(
        ontology.namespace,
        {
            iri: c
            for iri, c in renamed(ontology, "Product", "Offering").classes.items()
            if not iri.endswith("Regulation")
        },
        {iri: r for iri, r in ontology.relations.items() if not iri.endswith("compliesWith")},
        ontology.concepts,
        {f"{NS}Product": f"{NS}Offering"},
    )

    changes = diff(snapshot, without_regulation)

    assert changes.renamed_classes == {f"{NS}Product": f"{NS}Offering"}
    assert changes.removed_classes == (f"{NS}Regulation",)
    assert changes.added_classes == (f"{NS}Offering",)
    assert changes.removed_relations == (f"{NS}compliesWith",)
    assert not changes.empty
    assert diff(snapshot, ontology).empty
