"""Tests for bounded in-memory GitHub file content caching by (repo, blob SHA)."""

import httpx

from gopher.fetch import github, tools


def _make_handler(state: dict, content_calls: list[str]):
    """Mock GitHub API driven by mutable ``state`` for multi-fetch scenarios."""

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "/git/trees/" in path:
            blobs = [
                {
                    "path": file_path,
                    "type": "blob",
                    "size": len(entry["body"]),
                    "sha": entry["sha"],
                }
                for file_path, entry in state["files"].items()
            ]
            return httpx.Response(200, json={"tree": blobs, "truncated": False})
        if "/contents/" in path:
            rel_path = path.split("/contents/", 1)[1]
            content_calls.append(rel_path)
            entry = state["files"][rel_path]
            status = entry.get("status", 200)
            if status != 200:
                return httpx.Response(status, content=b"server error")
            body = entry.get("response_body", entry["body"])
            return httpx.Response(
                200,
                content=body,
                headers={"content-type": "application/vnd.github.raw; charset=utf-8"},
            )
        return httpx.Response(200, json=state["meta"])

    return handle


def test_reuses_unchanged_blobs_refetches_changed_and_drops_removed():
    body_a = b"# README\n" + b"alpha documentation line.\n" * 20
    body_b1 = b"def b():\n" + b"    return 'version one'\n" * 20
    body_b2 = b"def b():\n" + b"    return 'version two'\n" * 20
    body_c = b"def c():\n" + b"    return 'removed later'\n" * 20

    state = {
        "meta": {"default_branch": "main", "stargazers_count": 5, "language": "Python"},
        "files": {
            "README.md": {"sha": "sha-a-1", "body": body_a},
            "b.py": {"sha": "sha-b-1", "body": body_b1},
            "c.py": {"sha": "sha-c-1", "body": body_c},
        },
    }
    cache = github.FileContentCache(max_entries=16, max_chars=200_000)

    calls_1: list[str] = []
    with httpx.Client(transport=httpx.MockTransport(_make_handler(state, calls_1))) as c:
        first = tools.build_digest("https://github.com/org/repo", c, budget=20_000, cache=cache)
    assert sorted(calls_1) == ["README.md", "b.py", "c.py"]
    assert "version one" in first
    assert "removed later" in first

    # Change b.py (new SHA) and remove c.py; README.md stays unchanged.
    state["files"]["b.py"] = {"sha": "sha-b-2", "body": body_b2}
    del state["files"]["c.py"]

    calls_2: list[str] = []
    with httpx.Client(transport=httpx.MockTransport(_make_handler(state, calls_2))) as c:
        second = tools.build_digest("https://github.com/org/repo", c, budget=20_000, cache=cache)
    assert calls_2 == ["b.py"]
    assert "version two" in second
    assert "version one" not in second
    assert "removed later" not in second

    # Must match a cold fetch byte-for-byte.
    cold_calls: list[str] = []
    with httpx.Client(transport=httpx.MockTransport(_make_handler(state, cold_calls))) as c:
        cold = tools.build_digest("https://github.com/org/repo", c, budget=20_000, cache=None)
    assert sorted(cold_calls) == ["README.md", "b.py"]
    assert second == cold


def test_smaller_second_budget_reuses_cache_and_matches_cold_fetch():
    body_a = b"a" * 3_000
    body_b = b"b" * 3_000
    state = {
        "meta": {"default_branch": "main", "stargazers_count": 1, "language": "Python"},
        "files": {
            "a.py": {"sha": "sha-a", "body": body_a},
            "b.py": {"sha": "sha-b", "body": body_b},
        },
    }
    cache = github.FileContentCache(max_entries=16, max_chars=200_000)

    calls_large: list[str] = []
    with httpx.Client(transport=httpx.MockTransport(_make_handler(state, calls_large))) as c:
        large = tools.build_digest("https://github.com/org/repo", c, budget=20_000, cache=cache)
    assert sorted(calls_large) == ["a.py", "b.py"]

    calls_small: list[str] = []
    with httpx.Client(transport=httpx.MockTransport(_make_handler(state, calls_small))) as c:
        small = tools.build_digest("https://github.com/org/repo", c, budget=4_000, cache=cache)
    assert calls_small == []
    assert len(small) <= 4_000
    assert len(small) < len(large)

    cold_small_calls: list[str] = []
    with httpx.Client(transport=httpx.MockTransport(_make_handler(state, cold_small_calls))) as c:
        cold_small = tools.build_digest("https://github.com/org/repo", c, budget=4_000, cache=None)
    assert small == cold_small


def test_failed_empty_and_partial_responses_are_never_cached():
    state = {
        "meta": {"default_branch": "main", "stargazers_count": 1, "language": "Python"},
        "files": {
            "err.py": {"sha": "sha-err", "body": b"ok" * 100, "status": 500},
            "empty.py": {"sha": "sha-empty", "body": b"ok" * 100, "response_body": b""},
            "partial.py": {"sha": "sha-partial", "body": b"x" * 400, "response_body": b"x" * 200},
        },
    }
    cache = github.FileContentCache(max_entries=16, max_chars=200_000)

    calls_1: list[str] = []
    with httpx.Client(transport=httpx.MockTransport(_make_handler(state, calls_1))) as c:
        tools.build_digest("https://github.com/org/repo", c, budget=20_000, cache=cache)
    assert len(cache) == 0

    # Once responses succeed with complete bodies, a retry fetches all three again.
    state["files"] = {
        "err.py": {"sha": "sha-err", "body": b"e" * 250},
        "empty.py": {"sha": "sha-empty", "body": b"f" * 250},
        "partial.py": {"sha": "sha-partial", "body": b"p" * 250},
    }
    calls_2: list[str] = []
    with httpx.Client(transport=httpx.MockTransport(_make_handler(state, calls_2))) as c:
        tools.build_digest("https://github.com/org/repo", c, budget=20_000, cache=cache)
    assert sorted(calls_2) == ["empty.py", "err.py", "partial.py"]
    assert len(cache) == 3


def test_cache_evicts_lru_by_entry_count_and_total_chars_and_scopes_by_repo():
    cache = github.FileContentCache(max_entries=2, max_chars=100)
    cache.put("Org", "Repo", "s1", "1" * 40)
    cache.put("Org", "Repo", "s2", "2" * 40)
    # Touch s1 so s2 becomes least recently used.
    assert cache.get("org", "repo", "s1") == "1" * 40
    # Adding s3 evicts s2.
    cache.put("Org", "Repo", "s3", "3" * 40)
    assert cache.get("org", "repo", "s2") is None
    assert cache.get("org", "repo", "s1") == "1" * 40
    assert cache.get("org", "repo", "s3") == "3" * 40
    # Different repo with the same SHA must not collide.
    assert cache.get("org", "other-repo", "s1") is None

    # Character-bound eviction.
    char_cache = github.FileContentCache(max_entries=10, max_chars=100)
    char_cache.put("o", "r", "a", "a" * 60)
    char_cache.put("o", "r", "b", "b" * 60)
    assert char_cache.get("o", "r", "a") is None
    assert char_cache.get("o", "r", "b") == "b" * 60
    assert char_cache.total_chars == 60
