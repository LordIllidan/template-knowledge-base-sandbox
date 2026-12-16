-- Contextual chunks (docs/references/ingestion.md, Contextual chunks): a short description of where a chunk
-- sits in its document, generated at ingestion for sources with `contextualize: true`. It is embedded and
-- searched together with the chunk, but never cited. `context_version` says which contextualizer wrote it,
-- so a new prompt or model re-contextualizes only the chunks it has not seen.
ALTER TABLE chunk ADD COLUMN context text NOT NULL DEFAULT '';
ALTER TABLE chunk ADD COLUMN context_version text NOT NULL DEFAULT '';

-- A generated column cannot be redefined in place: drop it (and its index) and add it with the context.
ALTER TABLE chunk DROP COLUMN tsv;
ALTER TABLE chunk ADD COLUMN tsv tsvector GENERATED ALWAYS AS (
    setweight(to_tsvector('public.kb_text', heading), 'A')
    || setweight(to_tsvector('public.kb_text', content), 'B')
    || setweight(to_tsvector('public.kb_text', context), 'C')
) STORED;
CREATE INDEX chunk_tsv ON chunk USING gin (tsv);
