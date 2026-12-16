"""Configuration of ingestion (sources.yaml): where data comes from and how it is processed."""

from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kb.domain.ontology import Ontology, local_name


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Chunking(_Strict):
    max_chars: int = Field(default=1200, ge=200, le=8000)
    overlap_chars: int = Field(default=150, ge=0, le=2000)

    @model_validator(mode="after")
    def _overlap_below_size(self) -> Self:
        if self.overlap_chars >= self.max_chars:
            raise ValueError("overlap_chars must be smaller than max_chars")
        return self


class ExtractionProfile(_Strict):
    """Subset of the ontology one source is extracted with (empty lists = everything)."""

    classes: tuple[str, ...] = ()
    relations: tuple[str, ...] = ()
    enabled: bool = True


# connector -> (allowed options, required options)
_CONNECTOR_OPTIONS: dict[str, tuple[set[str], set[str]]] = {
    "filesystem": ({"path", "glob"}, set()),
    "http": ({"urls"}, {"urls"}),
    "git": ({"url", "ref", "path", "glob"}, {"url"}),
    "confluence": ({"url", "space"}, {"url", "space"}),
    "s3": ({"bucket", "prefix", "glob", "endpoint", "region"}, {"bucket"}),
    "sharepoint": ({"site", "drive", "path", "glob"}, {"site"}),
}
# Connectors that talk to remote systems with credentials: https only.
_HTTPS_ONLY = {"git", "confluence"}


class Source(_Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9-]{1,62}$")
    connector: Literal["filesystem", "http", "git", "confluence", "s3", "sharepoint"]
    options: dict[str, Any] = Field(default_factory=dict)
    schedule_minutes: int | None = Field(default=None, ge=1)
    chunking: Chunking = Chunking()
    extraction_profile: str = "default"
    acl: tuple[str, ...] = ()
    enabled: bool = True
    # Tenant the source's documents and facts belong to (multi-tenant deployments).
    tenant: str = Field(default="default", pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")
    # Push instead of polling: POST /api/sources/<id>/webhook signed with WEBHOOK_SECRET queues a sync.
    webhook: bool = False
    # Contextual chunks: a language model situates every chunk in its document before embedding (costs one
    # cached call per new chunk; offline a title-based context is used).
    contextualize: bool = False

    @model_validator(mode="after")
    def _options_fit_connector(self) -> Self:
        allowed, required = _CONNECTOR_OPTIONS[self.connector]
        unknown = sorted(set(self.options) - allowed)
        missing = sorted(required - set(self.options))
        if unknown or missing:
            raise ValueError(
                f"source {self.id} ({self.connector}): unknown options {unknown}, missing options {missing}"
            )
        urls = [str(u) for u in self.options.get("urls", [])] + (
            [str(self.options["url"])] if "url" in self.options else []
        )
        scheme = ("https://",) if self.connector in _HTTPS_ONLY else ("https://", "http://")
        if bad := [u for u in urls if not u.startswith(scheme)]:
            raise ValueError(f"source {self.id}: URLs must start with {' or '.join(scheme)}: {bad}")
        return self


def _default_profiles() -> dict[str, ExtractionProfile]:
    return {"default": ExtractionProfile()}


class SourcesConfig(_Strict):
    extraction_profiles: dict[str, ExtractionProfile] = Field(default_factory=_default_profiles)
    sources: tuple[Source, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        ids = [source.id for source in self.sources]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate source ids: {', '.join(duplicates)}")
        for source in self.sources:
            if source.extraction_profile not in self.extraction_profiles:
                raise ValueError(f"source {source.id}: unknown extraction_profile {source.extraction_profile}")
        return self

    @property
    def tenants(self) -> list[str]:
        """Tenants with at least one source, plus the default tenant."""
        return sorted({"default", *(s.tenant for s in self.sources)})

    def source(self, source_id: str) -> Source:
        for source in self.sources:
            if source.id == source_id:
                return source
        raise KeyError(f"unknown source {source_id}")

    def problems_with(self, ontology: Ontology) -> list[str]:
        """Profiles that name classes or relations the ontology does not have."""
        problems: list[str] = []
        known = {local_name(iri): iri for iri in [*ontology.classes, *ontology.relations]}
        for name, profile in self.extraction_profiles.items():
            for item in [*profile.classes, *profile.relations]:
                if item not in known and item not in known.values():
                    problems.append(f"extraction profile {name}: {item} is not in the ontology")
        return problems

    def ontology_for(self, profile_name: str, ontology: Ontology) -> Ontology:
        profile = self.extraction_profiles[profile_name]
        resolve = {local_name(iri): iri for iri in [*ontology.classes, *ontology.relations]}
        return ontology.profile(
            [resolve.get(item, item) for item in profile.classes],
            [resolve.get(item, item) for item in profile.relations],
        )


def parse_sources(data: Any) -> SourcesConfig:
    return SourcesConfig.model_validate(data or {})
