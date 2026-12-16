-- Temporal facts (docs/references/ontology.md, Temporal relations): validity period of relations whose type
-- is marked kbs:temporal. NULL = unknown or open. One row per (type, subject, object): the latest extraction
-- that states a bound wins for that bound.
ALTER TABLE relation ADD COLUMN valid_from date;
ALTER TABLE relation ADD COLUMN valid_to date;
