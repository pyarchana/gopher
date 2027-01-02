import httpx
import pytest

from gopher.fetch import github, tools


def _handler(tree_payload, meta=None, file_text="hello"):
    """Route the three GitHub endpoints the fetch path uses.

    /contents/ answers with the raw file body, as GitHub does when asked for
    application/vnd.github.raw. It used to answer with the JSON form, and
    after the switch to raw every digest test kept passing while reading
    that JSON as if it were the file.
    """
    meta = meta or {"default_branch": "main", "stargazers_count": 3, "language": "Python"}

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "/git/trees/" in path:
            return httpx.Response(200, json=tree_payload)
        if "/contents/" in path:
            return httpx.Response(
                200,
                content=file_text.encode(),
                headers={"content-type": "application/vnd.github.raw; charset=utf-8"},
            )
        return httpx.Response(200, json=meta)

    return handle


def _client(tree_payload, **kw):
    return httpx.Client(transport=httpx.MockTransport(_handler(tree_payload, **kw)))


def _blobs(*paths):
    return [{"path": p, "type": "blob", "size": 500} for p in paths]


# fetch_tree


def test_reports_not_truncated_when_the_api_says_so():
    payload = {"tree": _blobs("main.py"), "truncated": False}
    with _client(payload) as c:
        assert github.fetch_tree("o", "r", c).truncated is False


def test_reports_truncated_when_the_api_says_so():
    """The regression test for #4.

    The old implementation read data["tree"] and never looked at this
    flag, so a capped listing was rendered as a complete directory tree
    with nothing to indicate otherwise.
    """
    payload = {"tree": _blobs("main.py"), "truncated": True}
    with _client(payload) as c:
        assert github.fetch_tree("o", "r", c).truncated is True


def test_missing_truncated_key_is_treated_as_complete():
    with _client({"tree": _blobs("main.py")}) as c:
        assert github.fetch_tree("o", "r", c).truncated is False


def test_only_blobs_are_returned():
    payload = {
        "tree": [
            {"path": "src", "type": "tree"},
            {"path": "src/main.py", "type": "blob", "size": 100},
            {"path": "sub", "type": "commit"},
        ]
    }
    with _client(payload) as c:
        result = github.fetch_tree("o", "r", c)
    assert [b["path"] for b in result.blobs] == ["src/main.py"]


def test_branch_and_meta_come_from_the_repo_endpoint():
    payload = {"tree": _blobs("main.py")}
    meta = {"default_branch": "develop", "stargazers_count": 9}
    with _client(payload, meta=meta) as c:
        result = github.fetch_tree("o", "r", c)
    assert result.branch == "develop"
    assert result.meta["stargazers_count"] == 9


# the digest tells the truth about it


def _digest(tree_payload, **kw):
    with _client(tree_payload, **kw) as c:
        return tools.build_digest("https://github.com/o/r", c)


def test_digest_warns_when_the_listing_was_capped():
    out = _digest({"tree": _blobs("main.py", "README.md"), "truncated": True})

    assert "Partial listing" in out
    assert "Directory Tree (partial)" in out


def test_digest_says_nothing_when_the_listing_is_complete():
    out = _digest({"tree": _blobs("main.py", "README.md"), "truncated": False})

    assert "Partial listing" not in out
    assert "## Directory Tree" in out
    assert "(partial)" not in out


def test_the_warning_reports_how_many_files_were_seen():
    out = _digest({"tree": _blobs("a.py", "b.py", "c.py"), "truncated": True})

    assert "3 files came back before the cap" in out


def test_the_warning_comes_before_the_tree():
    """It is only useful if it is read first."""
    out = _digest({"tree": _blobs("main.py"), "truncated": True})

    assert out.index("Partial listing") < out.index("Directory Tree")


# the budget (#5)


def _big_repo(n_files=200, file_chars=5_000):
    payload = {"tree": _blobs(*[f"src/mod{i}/file{i}.py" for i in range(n_files)])}
    return payload, "x" * file_chars


def _digest_within(budget, n_files=200, file_chars=5_000):
    payload, text = _big_repo(n_files, file_chars)
    with _client(payload, file_text=text) as c:
        return tools.build_digest("https://github.com/o/r", c, budget=budget)


def test_digest_stays_within_budget():
    """The regression test for #5.

    With a fixed count of 10 files this returned whatever those 10 happened
    to weigh. Measured against real repos that ranged from 4,594 characters
    to 228,310, and anything over the client's limit was rejected whole.
    """
    for budget in (10_000, 20_000, 40_000):
        out = _digest_within(budget)
        assert len(out) <= budget, f"{len(out)} exceeded {budget}"


def test_long_repo_description_is_truncated_to_fit_budget():
    payload = {"tree": _blobs("main.py")}
    description = "x" * 20_000
    meta = {
        "default_branch": "main",
        "stargazers_count": 3,
        "language": "Python",
        "description": description,
    }
    budget = 10_000

    with _client(payload, meta=meta, file_text="print('hello') " * 20) as c:
        out = tools.build_digest("https://github.com/o/r", c, budget=budget)

    assert len(out) <= budget
    assert "... [description truncated]" in out
    assert "### `main.py`" in out
    assert "print('hello')" in out
    assert description not in out


def test_a_bigger_budget_returns_more():
    small = _digest_within(10_000)
    large = _digest_within(40_000)
    assert len(large) > len(small)


def test_the_tree_alone_cannot_eat_the_budget():
    """uv's tree measured 65,530 characters on its own."""
    out = _digest_within(20_000, n_files=5_000)
    tree_block = out.split("```")[1]
    assert len(tree_block) <= 20_000 * 0.25 + 200
    assert "more entries, omitted" in tree_block


def test_omitted_files_are_counted_in_the_heading():
    out = _digest_within(10_000, n_files=200)
    assert "omitted to fit 10,000 chars" in out


def test_a_small_repo_omits_nothing_and_says_nothing():
    payload = {"tree": _blobs("main.py", "README.md")}
    with _client(payload, file_text="real content, comfortably above the minimum floor" * 3) as c:
        out = tools.build_digest("https://github.com/o/r", c, budget=40_000)

    assert "omitted" not in out
    assert "2 of 2 shown" in out


def test_one_huge_file_cannot_crowd_out_the_rest():
    """Seven translated READMEs once filled 224,000 characters of one digest."""
    payload = {"tree": _blobs("a.md", "b.md", "c.md", "d.md")}
    with _client(payload, file_text="y" * 500_000) as c:
        out = tools.build_digest("https://github.com/o/r", c, budget=20_000)

    assert len(out) <= 20_000
    assert out.count("### `") >= 2, "one file consumed everything"


def test_files_below_the_floor_are_skipped():
    payload = {"tree": _blobs("main.py", "README.md")}
    with _client(payload, file_text="tiny") as c:
        out = tools.build_digest("https://github.com/o/r", c, budget=40_000)

    assert "0 of 2 shown" in out


def test_every_count_in_the_heading_is_formatted_the_same():
    """The regression test for #23.

    astral-sh/uv's heading read "4 of 1580 shown, 1,576 omitted": one count
    had a thousands separator and the other did not.
    """
    out = _digest_within(10_000, n_files=1_200, file_chars=5_000)
    heading = next(line for line in out.splitlines() if line.startswith("## Files ("))

    assert "of 1,200 shown" in heading
    assert "1200" not in heading


def test_the_file_count_is_no_longer_fixed_at_ten():
    out = _digest_within(40_000, n_files=200, file_chars=300)
    assert out.count("### `") > 10


# file content (#15, #21)


def _raw_handler(body: bytes, calls: list):
    def handle(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, request.headers.get("accept")))
        return httpx.Response(200, content=body)

    return handle


def _fetch(body: bytes, **kw):
    calls: list = []
    with httpx.Client(transport=httpx.MockTransport(_raw_handler(body, calls))) as c:
        return github.fetch_file_content("o", "r", "README.md", c, **kw), calls


def test_file_content_is_one_raw_request():
    """The regression test for #21.

    The fix for #15 asked for JSON, got an empty body for anything over
    1MB, then made a second request to the blobs endpoint and decoded base64
    about a third larger than the file.
    """
    got, calls = _fetch(b"# readme")

    assert got == "# readme"
    assert len(calls) == 1
    path, accept = calls[0]
    assert accept == "application/vnd.github.raw"
    assert "/git/blobs/" not in path


def test_a_file_over_one_megabyte_comes_back_whole():
    """The regression test for #15, still: large files must not vanish."""
    body = b"x" * 1_756_337
    got, calls = _fetch(body, expected_size=len(body))

    assert len(got) == len(body)
    assert len(calls) == 1


def test_raw_content_still_respects_the_cap():
    got, _ = _fetch(b"z" * 5_000, max_chars=100)

    assert got.startswith("z" * 100)
    assert "trimmed, showing first 100 of 5,000 chars" in got


def test_an_empty_body_for_a_non_empty_file_raises():
    """An empty string is exactly how a file used to vanish without a word."""
    with pytest.raises(github.EmptyContent, match="1,616,144 bytes"):
        _fetch(b"", expected_size=1_616_144)


def test_a_genuinely_empty_file_returns_empty():
    got, _ = _fetch(b"", expected_size=0)
    assert got == ""


def test_an_empty_body_without_a_known_size_returns_empty():
    """No tree size to compare against, so there is nothing to contradict."""
    got, _ = _fetch(b"")
    assert got == ""


def test_bytes_that_are_not_utf8_do_not_crash_the_digest():
    got, _ = _fetch(b"ok \xff\xfe still ok")
    assert got.startswith("ok ")
    assert got.endswith("still ok")


def test_a_file_that_comes_back_empty_is_named_in_the_digest():
    """Visible failure beats silent omission."""
    payload = {"tree": _blobs("README.md", "main.py")}
    with _client(payload, file_text="") as c:
        out = tools.build_digest("https://github.com/o/r", c, budget=40_000)

    assert "Could not fetch" in out
    assert "GitHub returned no content" in out


def test_exact_fit_build_tree_string():
    result = github.build_tree_string(_blobs("a.py", "b.py", "c.py"), max_chars=26)
    assert result.text == "├── a.py\n├── b.py\n└── c.py"
    assert result.shown == 3
    assert result.total == 3


def test_zero_limit_build_tree_string():
    result = github.build_tree_string(_blobs("a.py", "b.py", "c.py"), max_chars=0)
    assert result.text == ""
    assert result.shown == 0
    assert result.total == 3


def test_short_by_one_build_tree_string():
    result = github.build_tree_string(
        _blobs("a.py", "b.py", "c.py", "d.py", "e.py", "f.py", "g.py", "h.py", "i.py", "j.py"),
        max_chars=88,
    )
    assert "and 6 more entries" in result.text
    assert len(result.text) <= 88
    assert result.shown == 4
    assert result.total == 10


def test_nested_tree_build_tree_string():
    result = github.build_tree_string(
        _blobs(
            "src/a.py",
            "src/b.py",
            "src/c.py",
            "src/d.py",
            "src/e.py",
            "src/f.py",
            "src/g.py",
            "src/h.py",
        ),
        max_chars=100,
    )
    assert len(result.text) <= 100
    assert "and 5 more entries" in result.text
    assert result.shown == 4
    assert result.total == 9
