"""Optional semantic search over the context store, using a local Ollama model.

Kept apart from store.search on purpose. That one needs nothing but the store
and always works; this one needs a model and can be off or unreachable.
"""

import math

import httpx

from gopher.cache.store import MAX_HIT_CHARS, flatten
from gopher.config import EMBED_MODEL, EMBED_URL

#: Facts sent to Ollama in one request. Keeps the first search of a large
#: store from being a single request that outlasts the timeout.
BATCH_SIZE = 64

#: Embeddings of the facts seen by the last search, by the text embedded.
#:
#: Keying on the text is what keeps this fresh: a changed fact is a new text,
#: so its old vector can never be used for it. Held in memory only, so a
#: deleted fact leaves nothing behind on disk.
#:
#: Replaced as a whole and never changed in place, so a search that took a
#: reference to it can rely on it while another search runs.
_vectors: dict[str, list[float]] = {}


class SemanticSearchUnavailable(Exception):
    """Semantic search is off, or the model could not be used.

    The message says why and what to do about it, for the tool to pass on.
    """


def embed(texts: list[str]) -> list[list[float]]:
    """One unit-length vector per text, from the configured Ollama model.

    Every batch shares one connection. On Windows a new one to localhost can
    take two seconds, because IPv6 is tried first and Ollama listens on IPv4.
    """
    vectors: list[list[float]] = []
    with httpx.Client(timeout=120.0) as client:
        for start in range(0, len(texts), BATCH_SIZE):
            batch = texts[start : start + BATCH_SIZE]
            vectors.extend(_normalise(v) for v in _request(client, batch))
    return vectors


def _request(client: httpx.Client, batch: list[str]) -> list[list[float]]:
    try:
        response = client.post(EMBED_URL, json={"model": EMBED_MODEL, "input": batch})
        response.raise_for_status()
        vectors = response.json()["embeddings"]
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise SemanticSearchUnavailable(
                f"Ollama does not have the model {EMBED_MODEL!r}. "
                f"Run `ollama pull {EMBED_MODEL}` to get it."
            ) from exc
        raise SemanticSearchUnavailable(
            f"Ollama answered HTTP {exc.response.status_code} for the model {EMBED_MODEL!r}. "
            "Check that it is an embedding model."
        ) from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise SemanticSearchUnavailable(
            f"could not reach Ollama at {EMBED_URL}. Check that it is running."
        ) from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise SemanticSearchUnavailable(f"{EMBED_URL} did not return embeddings.") from exc

    if not isinstance(vectors, list) or len(vectors) != len(batch):
        raise SemanticSearchUnavailable(f"{EMBED_URL} did not return one embedding per text.")
    return vectors


def _normalise(vector: object) -> list[float]:
    """Scale to unit length, so a dot product is the cosine similarity.

    Raises SemanticSearchUnavailable for anything but a list of finite
    numbers. Python reads NaN and Infinity from JSON, and a NaN would put the
    ranking in an arbitrary order without any error.
    """
    try:
        if not isinstance(vector, list) or not vector:
            raise TypeError("not a list of numbers")
        if any(isinstance(x, bool) or not isinstance(x, int | float) for x in vector):
            raise TypeError("not a number")
        length = math.hypot(*vector)
        if not math.isfinite(length):
            raise ValueError("not finite")
    except (TypeError, ValueError, OverflowError) as exc:
        raise SemanticSearchUnavailable(
            f"{EMBED_URL} returned an embedding that is not a list of finite numbers. "
            f"Check that {EMBED_MODEL!r} is an embedding model."
        ) from exc
    return [x / (length or 1.0) for x in vector]


def _as_text(path: str, value: str) -> str:
    """A fact as the model sees it. Key paths read better as plain words."""
    return f"{path.replace('.', ' ').replace('_', ' ')}: {value}"


def search(data: dict, query: str, limit: int) -> tuple[list[dict], int]:
    """Rank every fact by its similarity in meaning to *query*.

    Returns the closest *limit* hits and how many facts were ranked. Raises
    SemanticSearchUnavailable if the feature is off or the model cannot be
    used.
    """
    if not EMBED_MODEL:
        raise SemanticSearchUnavailable(
            "it is off. To turn it on, pull an embedding model "
            "(`ollama pull all-minilm`), set GOPHER_EMBED_MODEL=all-minilm and "
            "restart the server."
        )

    global _vectors
    facts = flatten(data)
    if not query.strip() or not facts:
        return [], 0

    # Embed only what the last search did not see, and keep only what is still
    # stored. Another search can replace _vectors while the model answers, so
    # this one works from the cache as it was at the start. Nothing is replaced
    # until the model has answered for all of it.
    cached = _vectors
    texts = [_as_text(path, value) for path, value in facts]
    missing = [t for t in dict.fromkeys(texts) if t not in cached]
    target, *fresh = embed([query.strip(), *missing])
    known = cached | dict(zip(missing, fresh, strict=True))
    vectors = {t: known[t] for t in texts}

    if any(len(v) != len(target) for v in vectors.values()):
        # The model behind the name can change while the server runs. Start
        # over on the next search, or this would fail until a restart.
        _vectors = {}
        raise SemanticSearchUnavailable(
            f"the embeddings from {EMBED_MODEL!r} are not all the same size, so they "
            "cannot be compared. If the model was just replaced, search again."
        )
    _vectors = vectors

    ranked = [
        (sum(a * b for a, b in zip(target, vectors[text], strict=True)), path, value)
        for (path, value), text in zip(facts, texts, strict=True)
    ]
    # Rounded only for display, below. Rounding first would turn close scores
    # into ties and leave them to the alphabet.
    ranked.sort(key=lambda r: (-r[0], r[1]))

    hits: list[dict] = []
    for similarity, path, value in ranked[:limit]:
        shown = value
        if len(shown) > MAX_HIT_CHARS:
            shown = shown[:MAX_HIT_CHARS] + f"... [{len(value):,} chars total]"
        hits.append({"key": path, "value": shown, "similarity": round(similarity, 3)})
    return hits, len(ranked)
