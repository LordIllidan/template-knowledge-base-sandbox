---
name: add-source
description: Feed a new source into the knowledge base (sources.yaml entry, or a new connector or parser). Use when asked to index a folder, website, document store or system.
---

# Adding a source

Read docs/references/ingestion.md first.

1. **Configuration only?** If a `filesystem` path, a list of `http` URLs or a `git` repository is enough, add an entry to
   `sources.yaml`: `id`, `connector`, `options`, `schedule_minutes`, `chunking`, `extraction_profile`
   (an ontology subset if the source covers only part of the domain) and `acl` (groups that may read it;
   ask a human when unsure: a wrong ACL leaks documents). Run `just ontology` and `just sync <id>`.
2. **New connector** (a new kind of system): plan it first (`docs/exec-plans/active/`). Implement
   `Connector.fetch` in `src/kb/infrastructure/connectors.py`:
   - yield `RawDocument(uri, media_type, content, acl)`; the URI is stable for the same item;
   - stay inside the configured boundary (paths, hosts, tenants); validate options;
   - raise on errors (never return an empty listing on failure: the sync would delete nothing, but an
     empty list hides the outage); map the source's permissions to `acl` groups;
   - credentials only from settings/environment (`Settings`), never from `sources.yaml`.
   Register it in `bootstrap.py` and in the `connector` literal of `Source` (`application/sources.py`).
3. **New format**: extend `DefaultParser` or add a `Parser` (Markdown out, headings kept: chunking uses them).
   Built in: Markdown, text, HTML, PDF, DOCX, PPTX, XLSX; map new file extensions in `connectors.MEDIA_TYPES`.
4. **Tests first**: an integration test against a local directory or `httpx.MockTransport`, never the real
   system; eval cases with questions the new source answers.
5. A new package for the connector is a human decision (`uv add` is denied): name it and why in the PR.
