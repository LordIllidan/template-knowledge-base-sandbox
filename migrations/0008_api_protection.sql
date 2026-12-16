-- API protection (docs/references/retrieval-api.md, Limits and audit): token buckets per caller and endpoint
-- group, shared by every API instance (UNLOGGED: losing them on a crash only resets the limits), and an audit
-- trail of who asked what (the query text only when AUDIT_STORE_QUERIES is on).
CREATE UNLOGGED TABLE rate_bucket (
    subject text NOT NULL,
    bucket text NOT NULL,
    tokens double precision NOT NULL,
    updated_at timestamptz NOT NULL,
    PRIMARY KEY (subject, bucket)
);

CREATE TABLE audit_event (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(),
    subject text NOT NULL,
    action text NOT NULL,
    target text NOT NULL DEFAULT '',
    query_hash text,
    query text
);
CREATE INDEX audit_event_at ON audit_event (at);
CREATE INDEX audit_event_subject ON audit_event (subject, at);
