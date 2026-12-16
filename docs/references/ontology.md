# Ontology: what the knowledge graph may contain

The ontology in `ontology/` is the schema of the knowledge base. It is code: reviewed in pull requests,
checked by `just ontology`, versioned with `owl:versionInfo`.

| File | Standard | Used for |
|---|---|---|
| `core.ttl` | OWL | classes (`owl:Class`, `rdfs:subClassOf`) and relation types (`owl:ObjectProperty` with `rdfs:domain`, `rdfs:range`, `owl:SymmetricProperty`, `owl:TransitiveProperty`, `owl:inverseOf`) |
| `concepts.ttl` | SKOS | controlled vocabularies: `skos:prefLabel` / `skos:altLabel` (synonyms, other languages), `skos:broader` (hierarchy), concepts typed with a class (`a :Regulation`) |
| `shapes.ttl` | SHACL | constraints on the stored graph: cardinality, value classes, disjoint relations, warnings |

## How the ontology is used

1. **Extraction**: the model gets a JSON schema whose `type` and `relation` fields are enums of the local
   names in the extraction profile (`sources.yaml`), plus the definitions. It cannot express other types.
2. **Check** (`Ontology.check`): unknown classes or relations, relations between entities the model did not
   extract and relations whose subject/object classes do not fit domain/range (subclasses count) are
   rejected into `rejected_fact` with the reason. Symmetric relations are accepted in either direction.
3. **Normalization**: a name matching a concept label (case, accents and spacing ignored) becomes the
   concept's preferred label and links the entity to the concept, so "GDPR", "RODO" and "rozporządzenie
   2016/679" are one entity.
4. **Query expansion**: a question containing a concept label also searches its synonyms and narrower
   concepts ("urządzenia grzewcze" finds "pompa ciepła").
5. **Validation**: `just validate` (`kb ontology validate`) checks the stored graph against `shapes.ttl`
   with RDFS inference over `core.ttl`.

## Rules (`just ontology`, `Ontology.lint`)

- Every class and relation: `rdfs:label` in `pl` and `en`, a `skos:definition`, an identifier-like local name.
- Superclasses, domains, ranges and inverses exist; no `rdfs:subClassOf` cycles.
- Concepts: `skos:prefLabel @pl`; broader concepts exist; a typed concept uses a known class; no label is
  shared by two concepts (ambiguous).
- `sources.yaml` extraction profiles name only classes and relations of the ontology.

## Changing the ontology (skill `extend-ontology`)

| Change | Effect on stored data | What to do |
|---|---|---|
| New class / relation / concept | none | add eval cases; new facts appear as chunks are (re-)extracted |
| New synonym | entities created before may be duplicates | `kb graph-rebuild` after merging duplicates, or re-extract |
| Narrower domain/range, removed class or relation | existing facts may now be invalid | `just validate` shows violations; bump `EXTRACTOR_VERSION` to re-extract; remove invalid facts in a migration |
| New SHACL shape | none until validated | `just validate`; fix the data or the shape |

Prefer reusing well-known vocabularies (schema.org, Dublin Core, FIBO, domain standards) through
`rdfs:subClassOf` / `skos:exactMatch` to inventing names. Keep the ontology small: a class earns its place
when questions need to filter or traverse by it.

## Versions

The stored facts were extracted with some version of the ontology; changing it must say what happens to them.

- `kb ontology fingerprint`: a hash of the structure (classes, hierarchy, relations with domain/range and
  flags, concepts tied to classes, replacements) by local name, the same in every namespace. Labels and
  definitions are not structure.
- `ontology/CHANGELOG.md` must list the current fingerprint: `just ontology` fails otherwise. A structural
  change is a reviewed decision, not a side effect.
- Rename a class or relation: keep the old one with `owl:deprecated true` and `dcterms:isReplacedBy <new>`.
  Deprecated types are not extracted any more.
- After deploying: `kb ontology diff` lists added, removed and renamed types and how many stored facts each
  touches (exit 1 while the stored facts are behind); `kb ontology migrate`:
  - renamed types: entities and relations move to the new type (same-name entities merge, duplicate
    relations collapse with their evidence);
  - removed types: their facts become rejected facts for the curator (docs/references/curation.md), are
    deleted, and their chunks are extracted again by the worker's backfill;
  - the AGE projection is rebuilt and the new snapshot (`ontology_snapshot`) recorded. The first run only
    records the baseline.
- Added types need no migration; bump `EXTRACTOR_VERSION` to re-extract existing documents with them.

## Temporal relations

Some facts hold for a period: employment, partnership. Mark such a relation `kbs:temporal true`
(`@prefix kbs: <urn:kb:schema#>`); the fingerprint changes, so it needs a changelog entry.

- Extraction may give `valid_from` / `valid_to` (`YYYY`, `YYYY-MM` or `YYYY-MM-DD`: a year or month becomes its
  first day as a start, its last day as an end). Dates on other relations are ignored; a period ending before
  it starts is rejected.
- One stored relation per (type, subject, object): a later extraction stating a bound overrides that bound.
  A fact that was true twice (left and came back) keeps one period; model it as two relations if it matters.
- `as_of` (API `/api/graph/expand`, `/api/graph/paths`, MCP `expand_entity`) keeps only relations valid that
  day; unknown bounds count as open. Relations without dates are always included.

