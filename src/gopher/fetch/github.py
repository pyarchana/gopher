"""GitHub REST API access and directory-tree rendering."""

import os
import re
import threading
from collections import OrderedDict
from pathlib import PurePosixPath
from typing import NamedTuple

import httpx

DEFAULT_FILE_CACHE_MAX_ENTRIES = 256
DEFAULT_FILE_CACHE_MAX_CHARS = 8_000_000


class FileContentCache:
    """Thread-safe bounded in-memory LRU cache keyed by (owner, repo, blob SHA).

    Stores only complete, successfully fetched file bodies so callers can
    safely apply fresh per-call ``max_chars`` trimming and budget decisions.
    """

    def __init__(
        self,
        max_entries: int = DEFAULT_FILE_CACHE_MAX_ENTRIES,
        max_chars: int = DEFAULT_FILE_CACHE_MAX_CHARS,
    ) -> None:
        self.max_entries = max(0, max_entries)
        self.max_chars = max(0, max_chars)
        self._entries: OrderedDict[tuple[str, str, str], str] = OrderedDict()
        self._total_chars = 0
        self._lock = threading.Lock()

    @staticmethod
    def _key(owner: str, repo: str, sha: str) -> tuple[str, str, str]:
        return (owner.lower(), repo.lower(), sha)

    def get(self, owner: str, repo: str, sha: str) -> str | None:
        key = self._key(owner, repo, sha)
        with self._lock:
            value = self._entries.get(key)
            if value is None:
                return None
            self._entries.move_to_end(key)
            return value

    def put(self, owner: str, repo: str, sha: str, content: str) -> None:
        if not sha or self.max_entries == 0 or self.max_chars == 0:
            return
        if len(content) > self.max_chars:
            return
        key = self._key(owner, repo, sha)
        with self._lock:
            existing = self._entries.pop(key, None)
            if existing is not None:
                self._total_chars -= len(existing)
            self._entries[key] = content
            self._total_chars += len(content)
            while len(self._entries) > self.max_entries or self._total_chars > self.max_chars:
                _, evicted = self._entries.popitem(last=False)
                self._total_chars -= len(evicted)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._total_chars = 0

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    @property
    def total_chars(self) -> int:
        with self._lock:
            return self._total_chars


FILE_CONTENT_CACHE = FileContentCache()


def _trim_content(raw: str, max_chars: int | None) -> str:
    if max_chars is not None and len(raw) > max_chars:
        return (
            raw[:max_chars]
            + f"\n\n... [trimmed, showing first {max_chars:,} of {len(raw):,} chars]"
        )
    return raw


class RepoTree(NamedTuple):
    """A repository's file list, plus what we know about its completeness."""

    blobs: list[dict]
    meta: dict
    branch: str
    truncated: bool
    """True when GitHub capped the tree and blobs is only part of the repo."""


def parse_repo_url(url: str) -> tuple[str, str]:
    """Extract owner and repo name from a GitHub URL."""
    url = url.rstrip("/")
    m = re.search(r"github\.com[/:]([^/]+)/([^/\\.]+)", url)
    if not m:
        raise ValueError(f"Cannot parse GitHub repo URL: {url}")
    return m.group(1), m.group(2).removesuffix(".git")


def gh_headers(accept: str = "application/vnd.github+json") -> dict:
    token = os.environ.get("GITHUB_TOKEN")
    h = {"Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def fetch_tree(owner: str, repo: str, client: httpx.Client) -> RepoTree:
    """Return the repository's blobs via the Git Trees API.

    GitHub caps a recursive tree response and sets ``truncated`` when it
    does, at which point the list is some arbitrary prefix of the repo.
    That flag is carried out on the result rather than dropped, because a
    partial file list rendered as a complete directory tree is a wrong
    answer that looks like a right one.
    """
    repo_meta = client.get(f"https://api.github.com/repos/{owner}/{repo}", headers=gh_headers())
    repo_meta.raise_for_status()
    default_branch = repo_meta.json().get("default_branch", "main")

    tree_resp = client.get(
        f"https://api.github.com/repos/{owner}/{repo}/git/trees/{default_branch}",
        params={"recursive": "1"},
        headers=gh_headers(),
    )
    tree_resp.raise_for_status()
    data = tree_resp.json()

    blobs = [item for item in data.get("tree", []) if item["type"] == "blob"]
    return RepoTree(
        blobs=blobs,
        meta=repo_meta.json(),
        branch=default_branch,
        truncated=bool(data.get("truncated", False)),
    )


class EmptyContent(RuntimeError):
    """GitHub returned no bytes for a file the tree says is not empty."""


def fetch_file_content(
    owner: str,
    repo: str,
    path: str,
    client: httpx.Client,
    max_chars: int | None = None,
    expected_size: int | None = None,
    sha: str | None = None,
    cache: FileContentCache | None = FILE_CONTENT_CACHE,
) -> str:
    """Fetch one file, optionally trimmed to *max_chars*.

    Asks for the raw media type, which returns the file body directly in
    one request for files up to 100MB. The JSON form refuses anything over
    1MB with an empty body, and the blobs endpoint that works around that
    costs a second request and answers in base64 about a third larger.

    *expected_size* is the size the tree listing reported. When it is
    non-zero and the body comes back empty, this raises rather than
    returning "", because an empty string is exactly how a file used to
    vanish from a digest without anyone being told.

    When *sha* and *cache* are provided, complete decoded file contents are
    fetched from the immutable Git blob endpoint and reused by
    ``(owner, repo, sha)`` so branch updates between ``fetch_tree`` and this
    call cannot poison the cache under the old SHA. Only full HTTP 200
    responses (never HTTP 206 or ``Content-Range`` partial responses) that
    satisfy *expected_size* are cached; *max_chars* trimming is always
    applied fresh on return so smaller or larger budgets remain accurate.

    Sizing is the caller's decision because only the caller knows how much
    of the digest budget is left.
    """
    if sha and cache is not None:
        cached = cache.get(owner, repo, sha)
        if cached is not None:
            return _trim_content(cached, max_chars)

    url = (
        f"https://api.github.com/repos/{owner}/{repo}/git/blobs/{sha}"
        if sha
        else f"https://api.github.com/repos/{owner}/{repo}/contents/{path}"
    )
    resp = client.get(
        url,
        headers=gh_headers(accept="application/vnd.github.raw"),
    )
    resp.raise_for_status()

    if not resp.content and expected_size:
        raise EmptyContent(
            f"{path} is {expected_size:,} bytes in the tree but GitHub returned no content"
        )

    raw = resp.content.decode("utf-8", errors="replace")
    # Never cache partial responses (HTTP 206 / Content-Range) or bodies whose
    # byte length contradicts the size reported by the tree listing.
    is_partial = resp.status_code == 206 or any(k.lower() == "content-range" for k in resp.headers)
    size_ok = expected_size is None or len(resp.content) == expected_size
    if sha and cache is not None and resp.status_code == 200 and not is_partial and size_ok:
        cache.put(owner, repo, sha, raw)

    return _trim_content(raw, max_chars)


class TreeRender(NamedTuple):
    """A rendered tree, plus how much of it survived the character cap."""

    text: str
    shown: int
    total: int


def build_tree_string(blobs: list[dict], max_chars: int | None = None) -> TreeRender:
    """Render an ASCII directory tree from a flat blob list.

    With *max_chars* the render stops at a line boundary and says how many
    entries it left out, rather than letting the tree alone consume the
    whole digest.
    """
    tree: dict = {}
    for b in blobs:
        parts = PurePosixPath(b["path"]).parts
        node = tree
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = None

    lines: list[str] = []

    def render(node: dict, prefix: str = ""):
        items = sorted(node.items(), key=lambda x: (x[1] is None, x[0]))
        for i, (name, child) in enumerate(items):
            connector = "└── " if i == len(items) - 1 else "├── "
            lines.append(prefix + connector + name)
            if child is not None:
                extension = "    " if i == len(items) - 1 else "│   "
                render(child, prefix + extension)

    render(tree)

    if max_chars is None:
        return TreeRender("\n".join(lines), len(lines), len(lines))

    kept: list[str] = []
    used = 0
    for i, line in enumerate(lines):
        if used + len(line) + 1 > max_chars:
            kept.append(f"... and {len(lines) - i:,} more entries, omitted to fit the digest")
            return TreeRender("\n".join(kept), i, len(lines))
        kept.append(line)
        used += len(line) + 1
    return TreeRender("\n".join(kept), len(lines), len(lines))
