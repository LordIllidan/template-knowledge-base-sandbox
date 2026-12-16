---
name: extend-ontology
description: Add or change entity types, relations, synonyms or constraints of the knowledge graph (ontology/*.ttl). Use when asked to extract a new kind of fact, to recognize a synonym or to tighten what the graph may contain.
---

# Extending the ontology

Read docs/references/ontology.md first. The ontology is the schema of the knowledge: small, precise, reviewed.

1. **Start from questions.** Write the questions users will ask (and the documents that answer them) as
   cases in `eval/retrieval.yaml`; for extraction, golden facts (`extraction:`) with a short text. Run them
   and see them fail (test first). Do not change thresholds.
2. **Reuse before inventing**: does an existing class or relation fit (maybe as a subclass)? Is there a
   standard term (schema.org, Dublin Core, the domain's standard)? Record the mapping (`rdfs:subClassOf`,
   `skos:exactMatch`).
3. **core.ttl**: a class needs `rdfs:label` @pl and @en and a `skos:definition` that tells the model when to
   use it; a relation also needs `rdfs:domain` and `rdfs:range` (the most specific classes that always
   hold) and, when true, `owl:SymmetricProperty`, `owl:TransitiveProperty`, `owl:inverseOf`.
4. **concepts.ttl** for names: a `skos:Concept` with `skos:prefLabel @pl`, every synonym and abbreviation
   as `skos:altLabel`, `skos:broader` for hierarchy, typed with the class (`a :Regulation`) when entities
   of that class should be normalized to it.
5. **shapes.ttl** for rules across facts (at most one headquarters, required producer, disjoint relations).
6. `kb ontology fingerprint` and an entry in `ontology/CHANGELOG.md` (what changed, how stored facts move;
   rename = `owl:deprecated` + `dcterms:isReplacedBy`, never delete a type that has facts without saying so).
   `just ontology`, `just check`; on a local database with data `just validate` shows stored facts that the
   change makes invalid. If extraction behaviour changes, bump `EXTRACTOR_VERSION` in
   `src/kb/application/extraction.py` so chunks are re-extracted, and say so in the PR.
7. If an extraction profile in `sources.yaml` should include the new type, add it there.
8. PR via `prepare-pr`: list the ontology change under Risks (it changes what the graph accepts).
