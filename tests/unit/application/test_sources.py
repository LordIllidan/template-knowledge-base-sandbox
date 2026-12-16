import pytest
from pydantic import ValidationError

from kb.application.sources import parse_sources
from tests.unit.fakes import NS, sample_ontology


def test_sources_parse_with_defaults() -> None:
    config = parse_sources({"sources": [{"id": "docs", "connector": "filesystem"}]})

    source = config.source("docs")
    assert (source.chunking.max_chars, source.extraction_profile, source.acl) == (1200, "default", ())


@pytest.mark.parametrize(
    "data",
    [
        {"sources": [{"id": "a", "connector": "filesystem"}, {"id": "a", "connector": "http"}]},
        {"sources": [{"id": "a", "connector": "ftp"}]},
        {"sources": [{"id": "a", "connector": "filesystem", "extraction_profile": "missing"}]},
        {"sources": [{"id": "a", "connector": "filesystem", "chunking": {"max_chars": 300, "overlap_chars": 300}}]},
        {"sources": [{"id": "a", "connector": "filesystem", "unknown": 1}]},
        {"sources": [{"id": "a", "connector": "filesystem", "options": {"url": "https://x"}}]},
        {"sources": [{"id": "a", "connector": "http", "options": {"urls": ["ftp://x/a"]}}]},
        {"sources": [{"id": "a", "connector": "git"}]},
        {"sources": [{"id": "a", "connector": "git", "options": {"url": "http://git.example/r.git"}}]},
        {"sources": [{"id": "a", "connector": "git", "options": {"url": "file:///srv/repo"}}]},
        {
            "sources": [
                {"id": "a", "connector": "confluence", "options": {"url": "http://x.atlassian.net/wiki", "space": "K"}}
            ]
        },
        {"sources": [{"id": "a", "connector": "confluence", "options": {"url": "https://x.atlassian.net/wiki"}}]},
        {"sources": [{"id": "a", "connector": "s3", "options": {"prefix": "docs/"}}]},
        {"sources": [{"id": "a", "connector": "sharepoint", "options": {"site": "x", "bucket": "y"}}]},
    ],
)
def test_invalid_configuration_is_rejected(data: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        parse_sources(data)


def test_connector_options_are_accepted_when_complete() -> None:
    config = parse_sources(
        {
            "sources": [
                {"id": "web", "connector": "http", "options": {"urls": ["https://example.org/a"]}, "webhook": True},
                {
                    "id": "wiki",
                    "connector": "confluence",
                    "options": {"url": "https://x.atlassian.net/wiki", "space": "K"},
                },
                {"id": "files", "connector": "s3", "options": {"bucket": "b", "endpoint": "http://minio:9000"}},
                {"id": "sp", "connector": "sharepoint", "options": {"site": "contoso.sharepoint.com:/sites/hr"}},
                {
                    "id": "repo",
                    "connector": "git",
                    "options": {"url": "https://git.example/docs.git", "ref": "v1", "path": "docs", "glob": "**/*"},
                },
            ]
        }
    )

    assert config.source("repo").options["ref"] == "v1"
    assert config.source("web").webhook
    assert [s.connector for s in config.sources] == ["http", "confluence", "s3", "sharepoint", "git"]


def test_unknown_source_is_an_error() -> None:
    with pytest.raises(KeyError, match="unknown source"):
        parse_sources({}).source("nope")


def test_profiles_are_checked_against_the_ontology() -> None:
    config = parse_sources({"extraction_profiles": {"hr": {"classes": ["Person", "Robot"], "relations": ["worksFor"]}}})

    assert config.problems_with(sample_ontology()) == ["extraction profile hr: Robot is not in the ontology"]


def test_profile_resolves_local_names_to_the_ontology_subset() -> None:
    config = parse_sources(
        {"extraction_profiles": {"hr": {"classes": ["Person", "Organization", "Agent"], "relations": ["worksFor"]}}}
    )

    subset = config.ontology_for("hr", sample_ontology())

    assert set(subset.relations) == {f"{NS}worksFor"}
    assert f"{NS}Product" not in subset.classes
