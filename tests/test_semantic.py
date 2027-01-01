"""Semantic search, with fake vectors in place of Ollama."""

import json
import runpy

import httpx
import pytest

from gopher import config
from gopher.cache import semantic, store, tools

#: Words the fake model understands, and the direction each one points in.
#: "deadline" and "due" are close together, as a real model would have them.
MEANINGS = {
    "due": [1.0, 0.0, 0.0],
    "deadline": [0.9, 0.1, 0.0],
    "friday": [0.5, 0.5, 0.0],
    "editor": [0.0, 0.0, 1.0],
}


def _fake_vector(text: str) -> list[float]:
    vector = [0.0, 0.01, 0.0]
    for word, meaning in MEANINGS.items():
        if word in text.lower():
            vector = [a + b for a, b in zip(vector, meaning, strict=True)]
    return vector


@pytest.fixture
def ollama(tmp_path, monkeypatch):
    """Turn the feature on, with a throwaway store and a fake Ollama.

    Returns an object whose `requests` lists the texts sent in each call, and
    whose `reply` can be replaced to make the server misbehave.
    """
    monkeypatch.setattr(store, "CONTEXT_FILE", tmp_path / "context.json")
    monkeypatch.setattr(store, "ensure_data_dir", lambda: None)
    monkeypatch.setattr(semantic, "EMBED_MODEL", "fake-model")
    monkeypatch.setattr(semantic, "EMBED_URL", "http://ollama.test/api/embed")
    monkeypatch.setattr(semantic, "_vectors", {})

    class FakeOllama:
        def __init__(self):
            self.requests: list[list[str]] = []

        def reply(self, texts):
            return httpx.Response(200, json={"embeddings": [_fake_vector(t) for t in texts]})

        def handle(self, request):
            assert str(request.url) == "http://ollama.test/api/embed"
            body = json.loads(request.content)
            assert body["model"] == "fake-model"
            self.requests.append(body["input"])
            return self.reply(body["input"])

    fake = FakeOllama()
    real_client = httpx.Client
    monkeypatch.setattr(
        semantic.httpx,
        "Client",
        lambda **kwargs: real_client(transport=httpx.MockTransport(fake.handle), **kwargs),
    )
    return fake


def _search(query, limit=10):
    return json.loads(tools.semantic_search_context(query, limit))


def _keys(result):
    return [m["key"] for m in result["matches"]]


SAMPLE = {
    "projects": {"gopher": {"deadline": "30 September"}},
    "standup": "every Friday",
    "tools": {"editor": "vscode"},
}


# ranking


def test_finds_a_fact_that_substring_search_misses(ollama):
    """The case from #46."""
    store.write_context(SAMPLE)

    assert json.loads(tools.search_context("due date"))["total"] == 0
    assert _keys(_search("due date"))[0] == "projects.gopher.deadline"


def test_ranks_every_fact_closest_first(ollama):
    store.write_context(SAMPLE)
    got = _search("due date")

    assert _keys(got) == ["projects.gopher.deadline", "standup", "tools.editor"]
    scores = [m["similarity"] for m in got["matches"]]
    assert scores == sorted(scores, reverse=True)
    assert scores[0] > 0.9
    assert scores[-1] < 0.1


def test_similarity_ignores_vector_length(ollama):
    """Not every model returns unit vectors, and a long one must not win for it."""
    store.write_context({"a": "deadline", "b": "friday"})
    vectors = {"due date": [2.0, 0.0], "a: deadline": [1.0, 0.0], "b: friday": [50.0, 50.0]}
    ollama.reply = lambda texts: httpx.Response(
        200, json={"embeddings": [vectors[t] for t in texts]}
    )
    got = _search("due date")

    assert [(m["key"], m["similarity"]) for m in got["matches"]] == [("a", 1.0), ("b", 0.707)]


def test_equal_scores_are_ordered_by_key(ollama):
    store.write_context({"z": "deadline", "a": "deadline"})
    assert _keys(_search("due date")) == ["a", "z"]


def test_key_paths_are_embedded_as_plain_words(ollama):
    store.write_context({"projects": {"due_date": "friday"}})
    _search("when")
    assert ollama.requests == [["when", "projects due date: friday"]]


# limit


def test_limit_bounds_the_hits_but_total_counts_every_fact(ollama):
    store.write_context({f"key{i}": "deadline" for i in range(30)})
    got = _search("due date", limit=5)

    assert got["shown"] == len(got["matches"]) == 5
    assert got["total"] == 30


def test_a_limit_of_zero_returns_no_hits(ollama):
    store.write_context(SAMPLE)
    got = _search("due date", limit=0)
    assert (got["matches"], got["shown"], got["total"]) == ([], 0, 3)


def test_a_negative_limit_is_refused(ollama):
    """A slice would quietly drop hits from the end instead."""
    with pytest.raises(ValueError, match="non-negative"):
        tools.semantic_search_context("due date", limit=-1)


def test_a_long_value_is_trimmed_in_results(ollama):
    store.write_context({"essay": "x" * 5_000})
    value = _search("due date")["matches"][0]["value"]

    assert len(value) < 700
    assert "5,000 chars total" in value


# staying fresh


def test_unchanged_facts_are_embedded_once(ollama):
    store.write_context(SAMPLE)
    _search("due date")
    _search("editor")

    assert len(ollama.requests[0]) == 4
    assert ollama.requests[1] == ["editor"]


def test_a_changed_fact_is_embedded_again_and_reranked(ollama):
    store.write_context({"note": "friday", "other": "editor"})
    assert _keys(_search("editor"))[0] == "other"

    tools.update_context("other", "deadline")
    got = _search("due date")

    assert ollama.requests[1] == ["due date", "other: deadline"]
    assert got["matches"][0] == {"key": "other", "value": "deadline", "similarity": 0.994}


def test_a_new_fact_is_found(ollama):
    store.write_context({"note": "friday"})
    _search("due date")
    tools.update_context("launch", "deadline")
    assert _keys(_search("due date")) == ["launch", "note"]


def test_a_deleted_fact_is_dropped_from_results_and_memory(ollama):
    store.write_context({"secret": "deadline", "note": "friday"})
    _search("due date")
    tools.delete_context_key("secret")

    assert _keys(_search("due date")) == ["note"]
    assert list(semantic._vectors) == ["note: friday"]


def test_searching_writes_nothing_to_disk(ollama, tmp_path):
    store.write_context(SAMPLE)
    _search("due date")
    assert [p.name for p in tmp_path.iterdir()] == ["context.json"]


def test_a_large_store_is_embedded_in_batches(ollama, monkeypatch):
    monkeypatch.setattr(semantic, "BATCH_SIZE", 4)
    store.write_context({f"key{i}": f"fact {i}" for i in range(9)} | {"last": "deadline"})
    got = _search("due date")

    assert [len(r) for r in ollama.requests] == [4, 4, 3]
    assert _keys(got)[0] == "last"


# nothing to search


def test_a_blank_query_or_an_empty_store_never_calls_the_model(ollama):
    assert _search("due date")["matches"] == []
    store.write_context(SAMPLE)
    assert _search("   ")["matches"] == []
    assert ollama.requests == []


# off, offline and misbehaving


def test_off_by_default_and_says_how_to_turn_it_on(ollama, monkeypatch):
    monkeypatch.delenv("GOPHER_EMBED_MODEL", raising=False)
    monkeypatch.setattr(semantic, "EMBED_MODEL", runpy.run_path(config.__file__)["EMBED_MODEL"])
    store.write_context(SAMPLE)
    out = tools.semantic_search_context("due date")

    assert "GOPHER_EMBED_MODEL" in out
    assert "ollama pull" in out
    assert "search_context" in out
    assert ollama.requests == []


def _refused(_texts):
    raise httpx.ConnectError("connection refused")


def _timed_out(_texts):
    raise httpx.ReadTimeout("timed out")


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (_refused, "could not reach Ollama at http://ollama.test/api/embed"),
        (_timed_out, "could not reach Ollama"),
        (lambda _: httpx.Response(404, json={"error": "not found"}), "ollama pull fake-model"),
        (lambda _: httpx.Response(500, json={"error": "no embeddings"}), "HTTP 500"),
        (lambda _: httpx.Response(200, text="<html>"), "did not return embeddings"),
        (lambda _: httpx.Response(200, json={"response": "hi"}), "did not return embeddings"),
        (lambda _: httpx.Response(200, json={"embeddings": [[1.0]]}), "one embedding per text"),
    ],
    ids=["refused", "timeout", "no model", "server error", "not json", "wrong shape", "too few"],
)
def test_an_unusable_model_points_to_search_context(ollama, reply, reason):
    store.write_context(SAMPLE)
    ollama.reply = reply
    out = tools.semantic_search_context("due date")

    assert out.startswith("Semantic search is unavailable: ")
    assert reason in out
    assert out.endswith("Use search_context for a substring search.")


def test_search_recovers_once_the_model_is_back(ollama):
    store.write_context(SAMPLE)
    working = ollama.reply
    ollama.reply = _refused
    tools.semantic_search_context("due date")

    ollama.reply = working
    assert _keys(_search("due date"))[0] == "projects.gopher.deadline"


# configuration


def test_settings_in_dotenv_reach_the_config(monkeypatch):
    """config used to read the environment before .env was loaded into it."""
    monkeypatch.setenv("GOPHER_EMBED_MODEL", "")
    monkeypatch.setattr(
        "dotenv.load_dotenv", lambda: monkeypatch.setenv("GOPHER_EMBED_MODEL", "from-dotenv")
    )
    assert runpy.run_path(config.__file__)["EMBED_MODEL"] == "from-dotenv"


@pytest.mark.parametrize(
    ("ollama_url", "expected"),
    [
        ("http://localhost:11434/api/generate", "http://localhost:11434/api/embed"),
        ("http://box:8080/ollama/api/generate", "http://box:8080/ollama/api/embed"),
        ("http://localhost:11434/", "http://localhost:11434/api/embed"),
    ],
)
def test_embeddings_use_the_same_ollama_server(monkeypatch, ollama_url, expected):
    monkeypatch.setenv("GOPHER_OLLAMA_URL", ollama_url)
    assert runpy.run_path(config.__file__)["EMBED_URL"] == expected
