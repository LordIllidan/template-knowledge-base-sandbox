from dataclasses import replace

from kb.application.ontology_versions import OntologyVersionService
from kb.domain.ontology import Ontology
from kb.domain.ontology_versions import OntologySnapshot
from tests.unit.fakes import NS, FakeGraph, InMemoryKnowledgeBase, sample_ontology


def changed_ontology() -> Ontology:
    """Product renamed to Offering, Regulation and compliesWith removed."""
    ontology = sample_ontology()
    classes = {i: c for i, c in ontology.classes.items() if not i.endswith(("Product", "Regulation"))}
    classes[f"{NS}Offering"] = replace(ontology.classes[f"{NS}Product"], iri=f"{NS}Offering")
    manufactures = replace(ontology.relations[f"{NS}manufactures"], range=f"{NS}Offering")
    relations = {i: r for i, r in ontology.relations.items() if not i.endswith(("compliesWith", "manufactures"))}
    relations[manufactures.iri] = manufactures
    return Ontology(ontology.namespace, classes, relations, ontology.concepts, {f"{NS}Product": f"{NS}Offering"})


class Setup:
    def __init__(self, ontology: Ontology) -> None:
        self.store = InMemoryKnowledgeBase()
        self.graph = FakeGraph()
        self.service = OntologyVersionService(self.store, self.store, self.graph, ontology)
        self.store.save_snapshot(OntologySnapshot.of(sample_ontology()))

    def fact(self, subject: tuple[str, str], relation: str, obj: tuple[str, str], chunk_id: int) -> int:
        s, _ = self.store.resolve_entity(subject[0], f"{NS}{subject[1]}", None)
        o, _ = self.store.resolve_entity(obj[0], f"{NS}{obj[1]}", None)
        r = self.store.upsert_relation(f"{NS}{relation}", s, o)
        self.store.add_evidence(chunk_id, "x", [s, o], [r])
        return r


def test_first_migration_records_the_baseline() -> None:
    store = InMemoryKnowledgeBase()
    service = OntologyVersionService(store, store, FakeGraph(), sample_ontology())

    assert service.status().stored is None
    assert service.migrate().baseline
    assert service.status().up_to_date
    assert service.migrate().renamed == 0


def test_status_counts_the_facts_a_migration_would_touch() -> None:
    setup = Setup(changed_ontology())
    setup.fact(("Acme", "Organization"), "manufactures", ("Aura", "Product"), 1)
    setup.fact(("Aura", "Product"), "compliesWith", ("RODO", "Regulation"), 2)

    status = setup.service.status()

    assert not status.up_to_date
    assert status.affected == {f"{NS}Product": 1, f"{NS}Regulation": 1, f"{NS}compliesWith": 1}


def test_migration_renames_retires_and_requeues_affected_chunks() -> None:
    setup = Setup(changed_ontology())
    kept = setup.fact(("Acme", "Organization"), "manufactures", ("Aura", "Product"), 1)
    setup.fact(("Aura", "Product"), "compliesWith", ("RODO", "Regulation"), 2)
    setup.store.runs.update({(1, "x"), (2, "x")})

    report = setup.service.migrate()

    assert (report.renamed, report.retired_chunks) == (1, 1)
    assert {e.class_iri for e in setup.store.entities_by_id.values()} == {f"{NS}Organization", f"{NS}Offering"}
    assert set(setup.store.relations) == {kept}
    assert setup.store.forgotten == [2]
    assert (1, "x") in setup.store.runs
    assert [f.reason for f in setup.store.rejected.values()] == [
        "type removed from the ontology: Regulation, compliesWith"
    ]
    assert setup.service.status().up_to_date


def test_a_rename_onto_an_existing_entity_merges_them() -> None:
    ontology = changed_ontology()
    setup = Setup(ontology)
    setup.fact(("Acme", "Organization"), "manufactures", ("Aura", "Product"), 1)
    existing, _ = setup.store.resolve_entity("Aura", f"{NS}Offering", None)
    setup.store.add_evidence(3, "x", [existing], [])

    report = setup.service.migrate()

    assert report.merged_entities == 1
    assert [e.id for e in setup.store.entities_by_id.values() if e.name == "Aura"] == [existing]
