# Curation

Automation decides most facts; a human decides the rest. The curator works through the API (scope
`kb.curate`), the CLI (`kb entities ...`) or, read-only, an agent through the MCP tool `curation_queue`
(it may propose, never decide).

## Queue

| Item | Where from | Decisions |
|---|---|---|
| Rejected fact | extraction: the ontology did not allow it (unknown type, domain/range) | **accept** (only if the current ontology allows it), **dismiss** |
| Merge candidate | entity resolution (docs/references/entity-resolution.md) | **merge**, **reject** |

```
GET  /api/curation/rejected-facts?status=open|accepted|dismissed
POST /api/curation/rejected-facts/{id}/accept     409 when the ontology still rejects it
POST /api/curation/rejected-facts/{id}/dismiss
GET  /api/curation/merge-candidates?status=open|rejected
POST /api/curation/merge-candidates/{id}/merge
POST /api/curation/merge-candidates/{id}/reject
```

## Rules

- **A curator cannot override the ontology.** Accepting re-runs `Ontology.check` on the fact as it was
  extracted; if a type or a domain/range is still wrong, the answer is 409 with the reasons. When the fact is
  right and the ontology is wrong, change the ontology (skill `extend-ontology`), then accept. The stored
  graph as a whole is validated against the SHACL shapes by `kb ontology validate`.
- Accepted facts get evidence with extractor `curator:<subject>`: provenance shows who added them, and they
  live as long as their chunk (like any fact).
- Every decision is written to `curation_log` (curator, action, target, details); merges also to
  `entity_merge_log`.
- Decisions are idempotent per item: deciding a closed item is 404, a concurrent decision 409.
