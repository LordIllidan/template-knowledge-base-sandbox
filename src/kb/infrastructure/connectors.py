"""Source connectors. Add one by implementing `Connector.fetch` and registering it in bootstrap.py."""

import io
import mimetypes
import stat
import tempfile
from collections.abc import Iterator, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

import httpx
from dulwich import porcelain
from dulwich.object_store import iter_tree_contents
from dulwich.objects import Blob, Commit
from dulwich.repo import Repo

from kb.application.ports import RawDocument

MAX_BYTES = 20 * 1024 * 1024

# Not every platform's mimetypes table knows these; the parser picks the converter by media type.
MEDIA_TYPES = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
    ".html": "text/html",
    ".htm": "text/html",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def media_type_of(name: str) -> str | None:
    """Media type of a supported file (text or a format `DefaultParser` converts), None for anything else
    (images, archives, binaries): a broad glob such as **/* must not feed them to the parser as text."""
    suffix = Path(name).suffix.lower()
    guessed = MEDIA_TYPES.get(suffix) or mimetypes.guess_type(name)[0]
    if guessed is None:
        return None if suffix else "text/plain"
    return guessed if guessed.startswith("text/") or guessed in MEDIA_TYPES.values() else None


def _files(base: Path, glob: str) -> Iterator[RawDocument]:
    """Regular files under `base` matching `glob`, URI relative to `base`. Symlinks are skipped: they could
    point outside the source."""
    for file in sorted(base.glob(glob)):
        if file.is_symlink() or not file.is_file() or file.stat().st_size > MAX_BYTES:
            continue
        if media_type := media_type_of(file.name):
            yield RawDocument(file.relative_to(base).as_posix(), media_type, file.read_bytes())


def _subdirectory(root: Path, path: str) -> Path:
    base = (root / path).resolve()
    if not base.is_relative_to(root):
        raise ValueError(f"source path {base} is outside {root}")
    if not base.is_dir():
        # An empty listing would make the sync delete every document of the source.
        raise FileNotFoundError(f"source path {base} does not exist")
    return base


class FilesystemConnector:
    """Files under `path` matching `glob` (default **/*.md). The URI is the path relative to `path`."""

    def __init__(self, root: Path = Path()) -> None:
        self._root = root.resolve()

    def fetch(self, options: Mapping[str, Any]) -> Iterator[RawDocument]:
        base = _subdirectory(self._root, str(options.get("path", ".")))
        yield from _files(base, str(options.get("glob", "**/*.md")))


class HttpConnector:
    """A fixed list of URLs (`urls`). Only http(s); redirects are not followed."""

    def __init__(self, client: httpx.Client | None = None) -> None:
        self._client = client or httpx.Client(timeout=30.0, follow_redirects=False, headers={"User-Agent": "kb-ingest"})

    def fetch(self, options: Mapping[str, Any]) -> Iterator[RawDocument]:
        for item in options.get("urls", []):
            url = str(item)
            if not url.startswith(("https://", "http://")):
                raise ValueError(f"only http(s) URLs are allowed: {url}")
            response = self._client.get(url)
            response.raise_for_status()
            if len(response.content) > MAX_BYTES:
                continue
            media_type = response.headers.get("content-type", "text/html").split(";")[0].strip()
            yield RawDocument(url, media_type, response.content)


class GitConnector:
    """Files of a Git repository: `url` (https), `ref` (branch or tag, default main), `path` inside the
    repository (default the root) and `glob` (default **/*.md). Every sync takes a fresh shallow bare clone
    into a temporary directory and reads the blobs of the commit: nothing is checked out, so no line-ending
    conversion, symlinks or submodules, and no state is kept between syncs (unchanged files cost only their
    hash comparison). Private repositories: the token (GIT_TOKEN) is sent as HTTP basic auth with the username
    (GIT_USERNAME, default x-access-token for GitHub; GitLab takes oauth2). The URI is the path relative to
    `path`."""

    def __init__(self, username: str = "x-access-token", token: str = "", *, allow_local: bool = False) -> None:
        self._username = username
        self._token = token
        # Local paths are for tests: on a server they would read the service's own disk.
        self._allow_local = allow_local

    def fetch(self, options: Mapping[str, Any]) -> Iterator[RawDocument]:
        url = str(options.get("url", ""))
        if not (url.startswith("https://") or self._allow_local):
            raise ValueError(f"only https:// repository URLs are allowed: {url!r}")
        prefix = PurePosixPath(str(options.get("path", ".")))
        if prefix.is_absolute() or ".." in prefix.parts:
            raise ValueError(f"source path {prefix} is outside the repository")
        glob = str(options.get("glob", "**/*.md"))
        # The repository's context manager closes the pack files first, so the directory can be removed (Windows).
        with (
            tempfile.TemporaryDirectory(prefix="kb-git-") as directory,
            self._clone(url, directory, str(options.get("ref", "main"))) as repository,
        ):
            commit = repository[repository.head()]
            if not isinstance(commit, Commit):
                raise TypeError(f"{url} at {options.get('ref', 'main')} is not a commit")
            found = False
            for entry in iter_tree_contents(repository.object_store, commit.tree):
                path = PurePosixPath(entry.path.decode("utf-8", errors="replace"))
                if path != prefix and prefix not in path.parents and prefix != PurePosixPath("."):
                    continue
                found = True
                relative = path.relative_to(prefix)
                if not stat.S_ISREG(entry.mode) or not relative.full_match(glob):
                    continue
                blob = repository[entry.sha]
                media_type = media_type_of(path.name)
                if media_type and isinstance(blob, Blob) and len(blob.data) <= MAX_BYTES:
                    yield RawDocument(relative.as_posix(), media_type, blob.data)
            if not found:
                # An empty listing would make the sync delete every document of the source.
                raise FileNotFoundError(f"path {prefix} does not exist in {url} at {options.get('ref', 'main')}")

    def _clone(self, url: str, directory: str, ref: str) -> Repo:
        """Shallow bare clone of `ref`. The token goes as HTTP basic auth, never into the URL (logs)."""
        if self._token:
            return porcelain.clone(
                url,
                directory,
                bare=True,
                checkout=False,
                depth=1,
                branch=ref,
                errstream=io.BytesIO(),
                username=self._username,
                password=self._token,
            )
        return porcelain.clone(url, directory, bare=True, checkout=False, depth=1, branch=ref, errstream=io.BytesIO())
