-- Ontology versions (docs/references/ontology.md, Versions): the structure the stored facts were extracted
-- with. `kb ontology migrate` compares it with the current ontology and moves or retires facts.
CREATE TABLE ontology_snapshot (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    fingerprint text NOT NULL,
    classes text[] NOT NULL,
    relations text[] NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
