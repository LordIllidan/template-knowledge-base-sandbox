# Entity resolution

Extraction names entities as the text does, so one organisation can appear as "Nordwind" and "Nordwind
Sp. z o.o.". SKOS concepts (`ontology/concepts.ttl`) already merge known names at extraction time; entity
resolution catches the rest after the fact.

## Candidates

`EntityResolutionService.find_candidates` (worker job `find_merge_candidates` every
`ENTITY_RESOLUTION_MINUTES`, or `kb entities find`) proposes pairs of the **same class**:

| Signal | Setting | How |
|---|---|---|
| similar name | `ENTITY_NAME_SIMILARITY` (0.6) | trigram similarity of normalized names (`pg_trgm`, indexed) |
| similar embedding | `ENTITY_VECTOR_SIMILARITY` (0.92) | cosine similarity of entity embeddings, nearest older entity |

Entities tied to different SKOS concepts are never proposed. The older entity is the target. A pair is
proposed once: rejected pairs stay rejected.

## Decisions

- `kb entities list` / `merge <candidate>` / `reject <candidate>` (`--by` names who decided); the curator
  API (scope `kb.curate`) builds on the same service.
- `ENTITY_AUTO_MERGE_ABOVE` (unset by default) merges candidates at or above that score without a human.
  Set it only after reviewing what the candidates at that score look like.

## What a merge does

One transaction (`PostgresStore.merge_entities`):

1. Relations of the merged entity are re-pointed to the target. If the target already has the same relation,
   the evidence moves to it and the duplicate is dropped; a relation between the two merged entities is
   dropped (it would connect the target to itself).
2. Entity evidence moves to the target; a SKOS concept of the merged entity is kept if the target has none.
3. The merged name becomes an **alias** of the target (`entity_alias`): extraction resolves it to the target
   from then on, so re-extraction does not bring the duplicate back. Aliases of the merged entity move too.
4. The merged entity is deleted and the merge is written to `entity_merge_log` (who, when, what moved).

The AGE projection is updated in the same call (`GraphIndex.delete` + `upsert`). A merge is not undone
automatically: the log says what happened; to split, delete the alias and re-extract the affected chunks.
