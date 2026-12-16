# Ontology changelog

Every structural change of the ontology (classes, hierarchy, relations, domain/range, concepts tied to
classes, replacements) changes its fingerprint (`kb ontology fingerprint`). `just ontology` fails until the new
fingerprint is listed here with what changed and how stored facts move:

- renamed type: mark the old one `owl:deprecated true` with `dcterms:isReplacedBy` the new one; `kb ontology
  migrate` moves its facts;
- removed type: its facts go to the curator (rejected facts) and their chunks are extracted again;
- added type: nothing to migrate; bump `EXTRACTOR_VERSION` if existing documents should be re-extracted.

After deploying a change, run `kb ontology diff` (what will move) and `kb ontology migrate`.

## b44568691a39f816 — temporal relations

`worksFor` and `partnerOf` are `kbs:temporal`: extraction may date them (`valid_from` / `valid_to`), graph
queries take `as_of`. No facts move (`kb ontology migrate` only records the new snapshot).

## cd910d6015872fd2 — initial ontology

Classes Agent, Person, Organization, Product, Regulation, Location; relations worksFor, manufactures,
compliesWith, headquarteredIn, subsidiaryOf (transitive), partnerOf (symmetric); SKOS concepts of the sample
domain.
