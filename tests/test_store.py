import json

import pytest

from gopher.cache import store, tools


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    """Point the store at a throwaway context.json."""
    path = tmp_path / "context.json"
    monkeypatch.setattr(store, "CONTEXT_FILE", path)
    monkeypatch.setattr(store, "ensure_data_dir", lambda: None)
    return path


def _explode(*args, **kwargs):
    raise RuntimeError("disk full")


# read / write round trip


def test_read_missing_file_returns_empty(ctx):
    assert store.read_context_raw() == {}


def test_write_then_read_round_trips(ctx):
    store.write_context({"projects": {"gopher": "active"}})
    assert store.read_context_raw() == {"projects": {"gopher": "active"}}


def test_write_is_valid_json_on_disk(ctx):
    store.write_context({"a": "1"})
    assert json.loads(ctx.read_text(encoding="utf-8")) == {"a": "1"}


def test_write_preserves_non_ascii(ctx):
    store.write_context({"greeting": "नमस्ते"})
    assert store.read_context_raw() == {"greeting": "नमस्ते"}


# atomicity


def test_successful_write_leaves_no_temp_files(ctx):
    store.write_context({"a": "1"})
    assert sorted(p.name for p in ctx.parent.iterdir()) == ["context.json"]


def test_failed_write_preserves_the_previous_store(ctx, monkeypatch):
    """The regression test for #1.

    A write that dies partway must not destroy what was already there.
    Against the old implementation this fails, because opening with "w"
    truncated the file before serialising a single byte.
    """
    store.write_context({"good": "data"})

    monkeypatch.setattr(store.json, "dump", _explode)
    with pytest.raises(RuntimeError):
        store.write_context({"replacement": "data"})

    assert store.read_context_raw() == {"good": "data"}


def test_failed_write_cleans_up_its_temp_file(ctx, monkeypatch):
    store.write_context({"good": "data"})

    monkeypatch.setattr(store.json, "dump", _explode)
    with pytest.raises(RuntimeError):
        store.write_context({"replacement": "data"})

    assert sorted(p.name for p in ctx.parent.iterdir()) == ["context.json"]


def test_failed_first_write_leaves_no_store_behind(ctx, monkeypatch):
    monkeypatch.setattr(store.json, "dump", _explode)
    with pytest.raises(RuntimeError):
        store.write_context({"a": "1"})

    assert not ctx.exists()
    assert list(ctx.parent.iterdir()) == []


# set_nested: the normal cases


def test_creates_missing_sections():
    data = {}
    store.set_nested(data, ["projects", "gopher", "status"], "active")
    assert data == {"projects": {"gopher": {"status": "active"}}}


def test_overwrites_a_value_with_another_value():
    data = {"a": "old"}
    store.set_nested(data, ["a"], "new")
    assert data == {"a": "new"}


def test_adds_a_sibling_without_disturbing_others():
    data = {"projects": {"gopher": "active"}}
    store.set_nested(data, ["projects", "precedent"], "submitted")
    assert data == {"projects": {"gopher": "active", "precedent": "submitted"}}


# set_nested: refusals (#2)


def test_writing_through_a_value_is_refused():
    """The regression test for #2.

    The old implementation raised TypeError here, and AttributeError on
    paths a level deeper, both from inside setdefault and neither naming
    the key that actually caused it.
    """
    data = {"projects": "gopher"}
    with pytest.raises(store.ContextKeyConflict) as exc:
        store.set_nested(data, ["projects", "status"], "active")

    assert "'projects'" in str(exc.value)
    assert "delete_context_key" in str(exc.value)


def test_refused_write_leaves_the_original_value_intact():
    data = {"projects": "gopher"}
    with pytest.raises(store.ContextKeyConflict):
        store.set_nested(data, ["projects", "status"], "active")

    assert data == {"projects": "gopher"}


def test_deep_collision_names_the_offending_prefix():
    data = {"a": {"b": "scalar"}}
    with pytest.raises(store.ContextKeyConflict) as exc:
        store.set_nested(data, ["a", "b", "c", "d"], "x")

    assert "'a.b'" in str(exc.value)


def test_overwriting_a_section_with_a_value_is_refused():
    data = {"projects": {"gopher": "active", "precedent": "submitted"}}
    with pytest.raises(store.ContextKeyConflict) as exc:
        store.set_nested(data, ["projects"], "none")

    assert "'projects'" in str(exc.value)
    assert "2 key(s)" in str(exc.value)


def test_refused_overwrite_leaves_the_section_intact():
    data = {"projects": {"gopher": "active"}}
    with pytest.raises(store.ContextKeyConflict):
        store.set_nested(data, ["projects"], "none")

    assert data == {"projects": {"gopher": "active"}}


# the conflict surfaces through the tool, not just the helper


def test_update_context_tool_reports_the_conflict(ctx):
    tools.update_context("projects", "gopher")
    with pytest.raises(store.ContextKeyConflict):
        tools.update_context("projects.status", "active")

    assert store.read_context_raw() == {"projects": "gopher"}


# context key validation (#43)


@pytest.mark.parametrize(
    "key", ["", "   ", ".status", "projects.", "projects..status", "projects. \t.status"]
)
@pytest.mark.parametrize("operation", ["update", "delete"])
def test_invalid_context_key_leaves_store_unchanged(ctx, key, operation):
    # Even a malformed key already in the store must be left alone.
    data = {"other": "keep"}
    store.set_nested(data, key.split("."), "original")
    store.write_context(data)
    before = ctx.read_bytes()

    with pytest.raises(ValueError, match=r"projects\.gopher\.status"):
        if operation == "update":
            tools.update_context(key, "changed")
        else:
            tools.delete_context_key(key)

    assert ctx.read_bytes() == before


def test_update_and_delete_nested_context_key(ctx):
    store.write_context({"projects": {"gopher": {"owner": "Sam"}}})
    key = "projects.gopher.status"
    tools.update_context(key, "active")
    assert store.read_context_raw()["projects"]["gopher"] == {"owner": "Sam", "status": "active"}

    tools.delete_context_key(key)
    assert store.read_context_raw() == {"projects": {"gopher": {"owner": "Sam"}}}


# diary


@pytest.fixture
def diary(tmp_path, monkeypatch):
    """Point the diary at a throwaway file."""
    path = tmp_path / "diary.md"
    monkeypatch.setattr(store, "DIARY_FILE", path)
    monkeypatch.setattr(store, "ensure_data_dir", lambda: None)
    return path


def test_missing_diary_reads_as_empty(diary):
    assert store.split_entries(store.read_diary_raw()) == []
    assert tools.read_diary() == "(diary is empty)"


def test_entries_are_split_one_per_header(diary):
    tools.log_diary("first")
    tools.log_diary("second")
    tools.log_diary("third")

    assert len(store.split_entries(store.read_diary_raw())) == 3


def test_an_entry_containing_an_h2_stays_one_entry(diary):
    """The regression test for #3.

    The old implementation split on the literal "\\n## ", so this produced
    two entries and the timestamp header was severed from its own body.
    """
    tools.log_diary("## Notes\n\nsomething worth keeping")

    entries = store.split_entries(store.read_diary_raw())
    assert len(entries) == 1
    assert "## Notes" in entries[0]
    assert "something worth keeping" in entries[0]


def test_several_headings_in_one_body_still_one_entry(diary):
    tools.log_diary("## One\n\ntext\n\n## Two\n\nmore\n\n### Three\n\nend")

    assert len(store.split_entries(store.read_diary_raw())) == 1


def test_tagged_headers_are_recognised(diary):
    tools.log_diary("body", tag="GSOC")
    tools.log_diary("body", tag="GATE")

    entries = store.split_entries(store.read_diary_raw())
    assert len(entries) == 2
    assert "[GSOC]" in entries[0]
    assert "[GATE]" in entries[1]


def test_read_diary_returns_the_last_n(diary):
    for i in range(5):
        tools.log_diary(f"entry {i}")

    out = tools.read_diary(2)
    assert "entry 3" in out
    assert "entry 4" in out
    assert "entry 0" not in out


def test_read_diary_asking_for_more_than_exists(diary):
    tools.log_diary("only one")
    assert "only one" in tools.read_diary(50)


def test_read_diary_zero_returns_nothing(diary):
    """entries[-0:] is entries[0:], so the old code returned everything."""
    tools.log_diary("secret")
    assert "secret" not in tools.read_diary(0)


# retrieval (#9)


SAMPLE = {
    "projects": {
        "gopher": {"status": "active", "language": "Python"},
        "precedent": {"status": "submitted", "note": "agentic memory hackathon"},
    },
    "deadline": "2026-09-30",
    "editor": "vscode",
}


def test_flatten_turns_sections_into_dot_paths():
    got = dict(store.flatten(SAMPLE))
    assert got["projects.gopher.status"] == "active"
    assert got["deadline"] == "2026-09-30"
    assert "projects" not in got


def test_flatten_of_an_empty_store_is_empty():
    assert store.flatten({}) == []


def test_search_matches_a_key_path():
    hits, total = store.search(SAMPLE, "precedent", limit=20)
    assert total == 2
    assert all("precedent" in h["key"] for h in hits)


def test_search_matches_a_value():
    hits, _ = store.search(SAMPLE, "hackathon", limit=20)
    assert hits[0]["key"] == "projects.precedent.note"
    assert hits[0]["matched"] == "value"


def test_search_is_case_insensitive():
    assert store.search(SAMPLE, "PYTHON", limit=20)[1] == 1


def test_key_matches_come_before_value_matches():
    """A key hit is a stronger signal than a value that mentions the word."""
    data = {"vscode": "the editor", "editor": "vscode"}
    hits, _ = store.search(data, "vscode", limit=20)
    assert hits[0]["matched"] == "key"
    assert hits[1]["matched"] == "value"


def test_search_bounds_results_but_reports_the_real_total():
    data = {f"key{i}": "match me" for i in range(50)}
    hits, total = store.search(data, "match", limit=5)
    assert len(hits) == 5
    assert total == 50


def test_search_for_nothing_finds_nothing():
    assert store.search(SAMPLE, "   ", limit=20) == ([], 0)


def test_a_query_with_no_matches_returns_empty():
    assert store.search(SAMPLE, "kubernetes", limit=20) == ([], 0)


def test_a_long_value_is_trimmed_in_results():
    """The whole point of this tool is not returning more than fits."""
    data = {"essay": "x" * 5_000}
    hits, _ = store.search(data, "essay", limit=20)
    assert len(hits[0]["value"]) < 700
    assert "5,000 chars total" in hits[0]["value"]


def test_long_value_match_at_start_omits_only_trailing_text():
    value = "needle " + ("a" * 2_000)
    hits, total = store.search({"note": value}, "needle", limit=20)
    preview = hits[0]["value"]

    assert total == 1
    assert hits[0]["matched"] == "value"
    assert preview.startswith("needle ")
    assert not preview.startswith("...")
    assert preview.endswith(f"... [{len(value):,} chars total]")
    assert len(preview) < 700


def test_long_value_match_in_middle_is_centered_with_both_markers():
    before = "a" * 1_000
    after = "b" * 1_000
    value = f"{before}TARGET{after}"
    hits, total = store.search({"note": value}, "target", limit=20)
    preview = hits[0]["value"]

    assert total == 1
    assert preview.startswith("...")
    assert preview.endswith(f"... [{len(value):,} chars total]")
    assert "TARGET" in preview
    # Match should sit near the center of the excerpt.
    excerpt = preview.removeprefix("...").split("... [")[0]
    assert len(excerpt) == store.MAX_HIT_CHARS
    match_pos = excerpt.index("TARGET")
    assert abs((len(excerpt) - match_pos - len("TARGET")) - match_pos) <= 1


def test_long_value_match_at_end_omits_only_leading_text():
    value = ("a" * 2_000) + " tail-marker"
    hits, total = store.search({"note": value}, "tail-marker", limit=20)
    preview = hits[0]["value"]

    assert total == 1
    assert preview.startswith("...")
    assert preview.endswith(f"tail-marker [{len(value):,} chars total]")
    assert "... [" not in preview
    assert len(preview) < 700


def test_unusually_long_query_stays_bounded():
    needle = "q" * (store.MAX_HIT_CHARS + 150)
    value = ("a" * 300) + needle + ("b" * 300)
    hits, total = store.search({"note": value}, needle, limit=20)
    preview = hits[0]["value"]

    assert total == 1
    assert preview.startswith("...")
    assert preview.endswith(f"... [{len(value):,} chars total]")
    excerpt = preview.removeprefix("...").split("... [")[0]
    assert len(excerpt) == store.MAX_HIT_CHARS
    assert excerpt == needle[: store.MAX_HIT_CHARS]


def test_preview_preserves_original_casing():
    value = ("x" * 900) + " MiXeDCaSeToken " + ("y" * 900)
    hits, _ = store.search({"note": value}, "mixedcasetoken", limit=20)
    assert "MiXeDCaSeToken" in hits[0]["value"]


def test_preview_centers_match_after_unicode_case_expansion():
    # "İ" (U+0130, len 1) lowercases to "i\u0307" (len 2), shifting raw lowered
    # offsets past the real match position.
    value = ("İ" * 600) + "TARGET" + ("z" * 600)
    hits, total = store.search({"note": value}, "target", limit=20)
    preview = hits[0]["value"]

    assert total == 1
    assert preview.startswith("...")
    assert preview.endswith(f"... [{len(value):,} chars total]")
    assert "TARGET" in preview
    excerpt = preview.removeprefix("...").split("... [")[0]
    assert len(excerpt) == store.MAX_HIT_CHARS
    match_pos = excerpt.index("TARGET")
    assert abs((len(excerpt) - match_pos - len("TARGET")) - match_pos) <= 1


def test_short_value_is_left_alone():
    value = "Short note with MixedCase needle."
    hits, total = store.search({"note": value}, "needle", limit=20)
    assert total == 1
    assert hits[0]["value"] == value


def test_key_match_stays_first_and_starts_at_beginning():
    long_val = ("a" * 1_000) + " topic " + ("b" * 1_000)
    data = {
        "z_topic": long_val,
        "a_other": long_val,
    }
    hits, total = store.search(data, "topic", limit=20)

    assert total == 2
    assert [h["key"] for h in hits] == ["z_topic", "a_other"]
    assert [h["matched"] for h in hits] == ["key", "value"]
    assert hits[0]["value"].startswith("a" * 50)
    assert hits[1]["value"].startswith("...")
    assert "topic" in hits[1]["value"]


# scoped reads


def test_read_context_with_no_argument_returns_everything(ctx):
    """Backward compatible: this is in the README and in people's habits."""
    store.write_context(SAMPLE)
    assert json.loads(tools.read_context()) == SAMPLE


def test_read_context_scopes_to_a_section(ctx):
    store.write_context(SAMPLE)
    got = json.loads(tools.read_context("projects.gopher"))
    assert got == {"status": "active", "language": "Python"}


def test_read_context_of_a_single_value(ctx):
    store.write_context(SAMPLE)
    assert json.loads(tools.read_context("deadline")) == {"deadline": "2026-09-30"}


def test_read_context_of_a_missing_prefix_says_so(ctx):
    store.write_context(SAMPLE)
    assert "Nothing stored at" in tools.read_context("projects.nonexistent")


# the tool wrapper


def test_search_context_tool_reports_what_it_showed(ctx):
    store.write_context({f"key{i}": "match me" for i in range(50)})
    got = json.loads(tools.search_context("match", limit=5))

    assert got["query"] == "match"
    assert got["shown"] == 5
    assert got["total"] == 50
    assert len(got["matches"]) == 5


def test_search_context_beats_reading_the_whole_store(ctx):
    """The reason this phase exists."""
    store.write_context(
        {f"unrelated{i}": "noise " * 20 for i in range(200)} | {"deadline": "friday"}
    )

    whole = tools.read_context()
    found = tools.search_context("deadline")

    assert "friday" in found
    assert len(found) < len(whole) / 10


def test_text_before_the_first_header_is_not_an_entry(diary):
    diary.write_text("hand written preamble\n", encoding="utf-8")
    tools.log_diary("real entry")

    entries = store.split_entries(store.read_diary_raw())
    assert len(entries) == 1
    assert "preamble" not in entries[0]
