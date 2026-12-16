"""Document-system connectors and OCR against local fakes of their APIs (httpx MockTransport, an S3 client
stand-in): request shapes, paging, folders, formats and failures. No network."""

import io
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from pypdf import PdfWriter

from kb.application.ports import RawDocument
from kb.infrastructure.cloud_connectors import ConfluenceConnector, S3Connector, SharePointConnector
from kb.infrastructure.parsers import DefaultParser, DoclingServeOcr

pytestmark = pytest.mark.integration

WIKI = "https://acme.atlassian.net/wiki"


def client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_confluence_reads_every_page_of_a_space_across_pages() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/wiki/api/v2/spaces":
            return httpx.Response(200, json={"results": [{"id": "42"}]})
        if "cursor" not in str(request.url):
            assert request.url.params["body-format"] == "storage"
            page = {"id": "1", "title": "Gwarancja", "body": {"storage": {"value": "<p>5 lat</p>"}}}
            return httpx.Response(
                200, json={"results": [page], "_links": {"next": "/wiki/api/v2/spaces/42/pages?cursor=abc"}}
            )
        return httpx.Response(200, json={"results": [{"id": "2", "title": "Serwis", "body": {}}], "_links": {}})

    documents = list(ConfluenceConnector(client=client(handler)).fetch({"url": WIKI, "space": "HB"}))

    assert [d.uri for d in documents] == [f"{WIKI}/spaces/HB/pages/1", f"{WIKI}/spaces/HB/pages/2"]
    assert b"<title>Gwarancja</title>" in documents[0].content
    assert documents[0].media_type == "text/html"
    assert seen[-1] == f"{WIKI}/api/v2/spaces/42/pages?cursor=abc"


def test_confluence_unknown_space_is_an_error_not_an_empty_listing() -> None:
    empty = client(lambda _: httpx.Response(200, json={"results": []}))

    with pytest.raises(LookupError, match="HB"):
        list(ConfluenceConnector(client=empty).fetch({"url": WIKI, "space": "HB"}))


class FakeS3:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects
        self.calls: list[tuple[str, str]] = []

    def get_paginator(self, name: str) -> "FakeS3":
        assert name == "list_objects_v2"
        return self

    def paginate(self, Bucket: str, Prefix: str) -> Iterator[dict[str, Any]]:  # noqa: N803 - boto3 names
        self.calls.append((Bucket, Prefix))
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        yield {"Contents": [{"Key": k, "Size": len(self.objects[k])} for k in keys[:2]]}
        yield {"Contents": [{"Key": k, "Size": len(self.objects[k])} for k in keys[2:]]}

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803 - boto3 names
        return {"Body": io.BytesIO(self.objects[Key])}


def test_s3_reads_supported_objects_under_the_prefix() -> None:
    s3 = FakeS3(
        {
            "docs/": b"",
            "docs/a.md": b"# A",
            "docs/sub/b.pdf": b"%PDF",
            "docs/logo.png": b"\x89PNG",
            "other/c.md": b"# C",
        }
    )
    endpoints: list[tuple[str, str]] = []

    def factory(endpoint: str, region: str) -> FakeS3:
        endpoints.append((endpoint, region))
        return s3

    documents = list(S3Connector(factory).fetch({"bucket": "kb", "prefix": "docs/", "endpoint": "http://minio:9000"}))
    only_md = list(S3Connector(factory).fetch({"bucket": "kb", "prefix": "docs", "glob": "**/*.md"}))

    assert [(d.uri, d.media_type) for d in documents] == [("a.md", "text/markdown"), ("sub/b.pdf", "application/pdf")]
    assert [d.uri for d in only_md] == ["a.md"]
    assert endpoints[0] == ("http://minio:9000", "")
    assert s3.calls[0] == ("kb", "docs/")


def sharepoint_handler(requests: list[str]) -> Callable[[httpx.Request], httpx.Response]:
    graph = "https://graph.microsoft.com/v1.0"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requests.append(url)
        if "login.microsoftonline.com" in url:
            assert b"client_credentials" in request.content
            return httpx.Response(200, json={"access_token": "t"})
        assert request.headers["Authorization"] == "Bearer t"
        routes: dict[str, Any] = {
            f"{graph}/sites/contoso.sharepoint.com:/sites/hr": {"id": "site-1"},
            f"{graph}/sites/site-1/drives": {"value": [{"id": "d1", "name": "Documents"}]},
            f"{graph}/drives/d1/root:/Polityki:/children": {
                "value": [
                    {"id": "f1", "name": "urlop.docx", "size": 10, "file": {}},
                    {"id": "x1", "name": "Archiwum", "folder": {}},
                ],
                "@odata.nextLink": f"{graph}/drives/d1/root:/Polityki:/children?page=2",
            },
            f"{graph}/drives/d1/root:/Polityki:/children?page=2": {
                "value": [{"id": "f2", "name": "zdjecie.jpg", "size": 10, "file": {}}]
            },
            f"{graph}/drives/d1/root:/Polityki/Archiwum:/children": {
                "value": [{"id": "f3", "name": "stare.md", "size": 3, "file": {}}]
            },
        }
        if url.endswith("/content"):
            return httpx.Response(200, content=f"content of {url.split('/')[-2]}".encode())
        return httpx.Response(200, json=routes[url]) if url in routes else httpx.Response(404)

    return handler


def test_sharepoint_walks_folders_and_pages_of_a_library() -> None:
    requests: list[str] = []
    connector = SharePointConnector("tenant", "app", "secret", client(sharepoint_handler(requests)))

    documents = list(connector.fetch({"site": "contoso.sharepoint.com:/sites/hr", "path": "/Polityki/"}))

    assert [(d.uri, d.content) for d in documents] == [
        ("urlop.docx", b"content of f1"),
        ("Archiwum/stare.md", b"content of f3"),
    ]
    assert "tenant/oauth2/v2.0/token" in requests[0]
    with pytest.raises(LookupError, match="Dokumenty"):
        list(connector.fetch({"site": "contoso.sharepoint.com:/sites/hr", "drive": "Dokumenty"}))


def blank_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_scanned_pdfs_go_to_ocr_when_configured() -> None:
    def docling(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/convert/file"
        assert b'name="to_formats"' in request.content
        return httpx.Response(200, json={"document": {"md_content": "# Skan\n\nTreść ze skanu."}})

    ocr = DoclingServeOcr("http://docling:5001", client=client(docling))
    scan = RawDocument("skan.pdf", "application/pdf", blank_pdf())

    assert DefaultParser(ocr).parse(scan).text == "# Skan\n\nTreść ze skanu."
    assert DefaultParser().parse(scan).text == ""
