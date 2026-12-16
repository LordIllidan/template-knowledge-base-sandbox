"""Connectors for document systems: Confluence (Cloud REST v2), S3-compatible object storage (AWS S3, MinIO,
Ceph, R2) and SharePoint / OneDrive (Microsoft Graph). Each reads only what its source options name, fails
loudly instead of returning an empty listing, and takes credentials from settings, never from sources.yaml.
Permissions of the source system are not mapped: set the source's `acl` in sources.yaml."""

from collections.abc import Iterator, Mapping
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import boto3
import httpx

from kb.application.ports import RawDocument
from kb.infrastructure.connectors import MAX_BYTES, media_type_of

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client


def _matches(relative: str, glob: str) -> bool:
    return PurePosixPath(relative).full_match(glob)


class ConfluenceConnector:
    """Pages of one space (`space`) at `url` (https://<site>.atlassian.net/wiki), as HTML with the page title.
    Authentication: CONFLUENCE_USER (e-mail) + CONFLUENCE_TOKEN (API token), HTTP basic."""

    def __init__(self, user: str = "", token: str = "", client: httpx.Client | None = None) -> None:
        self._client = client or httpx.Client(timeout=60.0, auth=(user, token) if token else None)

    def fetch(self, options: Mapping[str, Any]) -> Iterator[RawDocument]:
        base = str(options["url"]).rstrip("/")
        space_key = str(options["space"])
        spaces = self._get(f"{base}/api/v2/spaces", {"keys": space_key}).get("results", [])
        if not spaces:
            raise LookupError(f"Confluence space {space_key} not found at {base}")
        url: str | None = f"{base}/api/v2/spaces/{spaces[0]['id']}/pages"
        params: dict[str, Any] | None = {"body-format": "storage", "limit": 100, "status": "current"}
        while url:
            page = self._get(url, params)
            for item in page.get("results", []):
                html = item.get("body", {}).get("storage", {}).get("value", "")
                title = str(item.get("title", ""))
                content = f"<html><head><title>{title}</title></head><body>{html}</body></html>".encode()
                if len(content) <= MAX_BYTES:
                    yield RawDocument(f"{base}/spaces/{space_key}/pages/{item['id']}", "text/html", content)
            following = page.get("_links", {}).get("next")
            url, params = (f"{base.removesuffix('/wiki')}{following}" if following else None), None

    def _get(self, url: str, params: Mapping[str, Any] | None) -> dict[str, Any]:
        response = self._client.get(url, params=params)
        response.raise_for_status()
        result: dict[str, Any] = response.json()
        return result


def _s3_client(endpoint: str, region: str) -> Any:
    return boto3.client("s3", endpoint_url=endpoint or None, region_name=region or None)


class S3Connector:
    """Objects under `prefix` of `bucket` matching `glob` (default **/*), supported formats only. `endpoint`
    for MinIO and other S3-compatible stores; credentials from the standard AWS chain (AWS_ACCESS_KEY_ID /
    AWS_SECRET_ACCESS_KEY, a role, a profile). The URI is the key relative to the prefix."""

    def __init__(self, client_factory: Any = None) -> None:
        self._client_factory = client_factory or _s3_client

    def fetch(self, options: Mapping[str, Any]) -> Iterator[RawDocument]:
        client: S3Client = self._client_factory(str(options.get("endpoint", "")), str(options.get("region", "")))
        bucket = str(options["bucket"])
        prefix = str(options.get("prefix", "")).lstrip("/")
        glob = str(options.get("glob", "**/*"))
        paginator = client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for item in page.get("Contents", []):
                key = item["Key"]
                relative = key[len(prefix) :].lstrip("/")
                media_type = media_type_of(relative)
                if not relative or key.endswith("/") or media_type is None or not _matches(relative, glob):
                    continue
                if item.get("Size", 0) > MAX_BYTES:
                    continue
                body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
                yield RawDocument(relative, media_type, body)


GRAPH = "https://graph.microsoft.com/v1.0"


class SharePointConnector:
    """Files of a SharePoint site's document library: `site` (contoso.sharepoint.com:/sites/handbook), `drive`
    (library name, default Documents), `path` (folder, default the root) and `glob` (default **/*). App-only
    access with SHAREPOINT_TENANT_ID / SHAREPOINT_CLIENT_ID / SHAREPOINT_CLIENT_SECRET (Entra app with
    Sites.Selected or Sites.Read.All). The URI is the path relative to `path`."""

    def __init__(
        self, tenant_id: str = "", client_id: str = "", client_secret: str = "", client: httpx.Client | None = None
    ) -> None:
        self._credentials = (tenant_id, client_id, client_secret)
        # Downloads redirect to a pre-authenticated storage URL.
        self._client = client or httpx.Client(timeout=60.0, follow_redirects=True)

    def fetch(self, options: Mapping[str, Any]) -> Iterator[RawDocument]:
        headers = {"Authorization": f"Bearer {self._token()}"}
        site = self._get(f"{GRAPH}/sites/{options['site']}", headers)
        drive_name = str(options.get("drive", "Documents"))
        drives = self._get(f"{GRAPH}/sites/{site['id']}/drives", headers).get("value", [])
        drive = next((d for d in drives if d.get("name") == drive_name), None)
        if drive is None:
            raise LookupError(f"document library {drive_name!r} not found in {options['site']}")
        root = str(options.get("path", "")).strip("/")
        yield from self._walk(drive["id"], root, "", str(options.get("glob", "**/*")), headers)

    def _walk(
        self, drive_id: str, root: str, relative: str, glob: str, headers: dict[str, str]
    ) -> Iterator[RawDocument]:
        folder = "/".join(p for p in (root, relative) if p)
        url: str | None = (
            f"{GRAPH}/drives/{drive_id}/root:/{quote(folder)}:/children"
            if folder
            else f"{GRAPH}/drives/{drive_id}/root/children"
        )
        while url:
            page = self._get(url, headers)
            for item in page.get("value", []):
                name = f"{relative}/{item['name']}" if relative else str(item["name"])
                if "folder" in item:
                    yield from self._walk(drive_id, root, name, glob, headers)
                    continue
                media_type = media_type_of(name)
                if media_type is None or not _matches(name, glob) or int(item.get("size", 0)) > MAX_BYTES:
                    continue
                response = self._client.get(f"{GRAPH}/drives/{drive_id}/items/{item['id']}/content", headers=headers)
                response.raise_for_status()
                yield RawDocument(name, media_type, response.content)
            url = page.get("@odata.nextLink")

    def _token(self) -> str:
        tenant, client_id, secret = self._credentials
        response = self._client.post(
            f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
            data={
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": secret,
                "scope": "https://graph.microsoft.com/.default",
            },
        )
        response.raise_for_status()
        return str(response.json()["access_token"])

    def _get(self, url: str, headers: dict[str, str]) -> dict[str, Any]:
        response = self._client.get(url, headers=headers)
        response.raise_for_status()
        result: dict[str, Any] = response.json()
        return result
