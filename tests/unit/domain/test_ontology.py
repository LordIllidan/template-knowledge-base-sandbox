from dataclasses import replace
from datetime import date

from kb.domain.model import ExtractedEntity, ExtractedRelation, Extraction, RelationView
from kb.domain.ontology import Concept, Ontology, OntologyClass, OntologyRelation, local_name
from tests.unit.fakes import NS, extraction, sample_ontology


def test_local_name_is_the_last_iri_segment() -> None:
    assert local_name("https://example.org/o#Person") == "Person"
    assert local_name("https://example.org/o/worksFor") == "worksFor"


def test_subclasses_satisfy_their_superclass() -> None:
    ontology = sample_ontology()

    assert ontology.is_a(f"{NS}Person", f"{NS}Agent")
    assert not ontology.is_a(f"{NS}Agent", f"{NS}Person")


def test_check_accepts_facts_that_respect_domain_and_range() -> None:
    checked = sample_ontology().check(
        extraction([("Anna Kowalska", "Person"), ("Acme", "Organization")], [("Anna Kowalska", "worksFor", "Acme")])
    )

    assert [e.name for e in checked.entities] == ["Anna Kowalska", "Acme"]
    assert [(r.subject, local_name(r.relation_iri), r.object) for r in checked.relations] == [
        ("Anna Kowalska", "worksFor", "Acme")
    ]
    assert checked.rejections == ()


def test_check_rejects_relation_in_the_wrong_direction() -> None:
    checked = sample_ontology().check(
        extraction([("Anna", "Person"), ("Acme", "Organization")], [("Acme", "worksFor", "Anna")])
    )

    assert checked.relations == ()
    assert "worksFor goes from Person to Organization" in checked.rejections[0].reason


def test_check_turns_around_symmetric_relations() -> None:
    checked = sample_ontology().check(
        extraction([("Acme", "Organization"), ("Beta", "Organization")], [("Beta", "partnerOf", "Acme")])
    )

    assert len(checked.relations) == 1


def test_check_rejects_unknown_types_and_dangling_relations() -> None:
    checked = sample_ontology().check(
        extraction(
            [("Mars", "Planet"), ("Acme", "Organization"), ("", "Person")],
            [("Acme", "owns", "Mars"), ("Acme", "manufactures", "Ghost")],
        )
    )

    reasons = [r.reason for r in checked.rejections]
    assert [e.name for e in checked.entities] == ["Acme"]
    assert any("unknown class" in r for r in reasons)
    assert any("name must have" in r for r in reasons)
    assert any("unknown relation" in r for r in reasons)
    assert any("must be extracted entities" in r for r in reasons)


def test_check_merges_entities_with_the_same_normalized_name() -> None:
    checked = sample_ontology().check(extraction([("ACME", "Organization"), ("Acme ", "Organization")]))

    assert len(checked.entities) == 1


def test_concept_for_matches_alternative_labels_of_a_compatible_class() -> None:
    ontology = sample_ontology()

    concept = ontology.concept_for("general data protection regulation", f"{NS}Regulation")

    assert concept is not None
    assert concept.pref_labels["pl"] == "RODO"
    assert ontology.concept_for("GDPR", f"{NS}Person") is None
    assert ontology.concept_for("nieznane") is None


def test_expansion_terms_add_synonyms_and_narrower_concepts() -> None:
    terms = sample_ontology().expansion_terms("Jakie urządzenie grzewcze polecacie?")

    assert "ogrzewanie" in terms
    assert "pompa ciepła" in terms
    assert "urządzenie grzewcze" not in terms


def test_profile_keeps_relations_between_kept_classes_only() -> None:
    ontology = sample_ontology()

    profile = ontology.profile([f"{NS}Person", f"{NS}Organization", f"{NS}Agent"])

    assert set(profile.relations) == {f"{NS}worksFor", f"{NS}partnerOf"}


def test_lint_accepts_a_complete_ontology() -> None:
    assert sample_ontology().lint() == []


def test_lint_reports_missing_labels_unknown_references_and_cycles() -> None:
    ontology = sample_ontology()
    broken = replace(
        ontology,
        classes={
            **ontology.classes,
            f"{NS}A": OntologyClass(f"{NS}A", {"pl": "A"}, "", (f"{NS}B",)),
            f"{NS}B": OntologyClass(f"{NS}B", {"pl": "B", "en": "B"}, "B.", (f"{NS}A",)),
            f"{NS}bad-name": OntologyClass(f"{NS}bad-name", {"pl": "x", "en": "x"}, "x."),
        },
        relations={
            **ontology.relations,
            f"{NS}r": OntologyRelation(f"{NS}r", {"pl": "r", "en": "r"}, f"{NS}Nope", f"{NS}A", "r.", inverse=f"{NS}q"),
        },
        concepts={
            **ontology.concepts,
            f"{NS}Dup": Concept(f"{NS}Dup", "", {"pl": "rodo"}, broader=(f"{NS}Missing",), class_iri=f"{NS}Ghost"),
        },
    )

    problems = "\n".join(broken.lint())

    assert "A: missing rdfs:label @en" in problems
    assert "A: missing skos:definition" in problems
    assert "A: rdfs:subClassOf cycle" in problems
    assert "bad-name: local name must be an identifier" in problems
    assert "r: unknown rdfs:domain" in problems
    assert "r: unknown owl:inverseOf" in problems
    assert "Dup: unknown skos:broader" in problems
    assert "Dup: concept typed with unknown class" in problems
    assert "Dup: label 'rodo' is also used by GDPR" in problems


def test_label_falls_back_to_local_name() -> None:
    ontology = sample_ontology()

    assert ontology.label(f"{NS}worksFor") == "pracuje dla"
    assert ontology.label(f"{NS}worksFor", "en") == "works for"
    assert ontology.label(f"{NS}Unknown") == "Unknown"


def temporal_ontology() -> Ontology:
    ontology = sample_ontology()
    works_for = replace(ontology.relations[f"{NS}worksFor"], temporal=True)
    return Ontology(ontology.namespace, ontology.classes, {**ontology.relations, works_for.iri: works_for})


PEOPLE = (ExtractedEntity("Anna", f"{NS}Person"), ExtractedEntity("Acme", f"{NS}Organization"))


def test_dates_are_kept_only_for_temporal_relations() -> None:
    dated = ExtractedRelation("Anna", f"{NS}worksFor", "Acme", date(2019, 1, 1), date(2021, 12, 31))
    plain = ExtractedRelation("Acme", f"{NS}partnerOf", "Acme", date(2019, 1, 1))

    checked = temporal_ontology().check(Extraction(PEOPLE, (dated,)))
    undated = sample_ontology().check(Extraction(PEOPLE, (dated,)))
    ignored = temporal_ontology().check(Extraction(PEOPLE, (plain,)))

    assert (checked.relations[0].valid_from, checked.relations[0].valid_to) == (date(2019, 1, 1), date(2021, 12, 31))
    assert undated.relations[0].valid_from is None
    assert all(r.valid_from is None for r in ignored.relations)


def test_a_period_ending_before_it_starts_is_rejected() -> None:
    backwards = ExtractedRelation("Anna", f"{NS}worksFor", "Acme", date(2022, 1, 1), date(2020, 1, 1))

    checked = temporal_ontology().check(Extraction(PEOPLE, (backwards,)))

    assert checked.relations == ()
    assert checked.rejections[0].reason == "valid_from is after valid_to"


def test_validity_on_a_day_treats_missing_bounds_as_open() -> None:
    relation = RelationView(1, f"{NS}worksFor", 1, 2, (), date(2019, 1, 1), date(2021, 12, 31))
    open_ended = RelationView(2, f"{NS}worksFor", 1, 2, (), date(2023, 1, 1))

    assert relation.valid_on(date(2020, 6, 1))
    assert not relation.valid_on(date(2022, 1, 1))
    assert not open_ended.valid_on(date(2022, 12, 31))
    assert open_ended.valid_on(date(2030, 1, 1))
    assert RelationView(3, "x", 1, 2).valid_on(date(1900, 1, 1))
