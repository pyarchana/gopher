# Gopher

[![CI](https://github.com/pyarchana/gopher/actions/workflows/ci.yml/badge.svg)](https://github.com/pyarchana/gopher/actions/workflows/ci.yml)

One MCP server that fetches, caches, and digests context for Claude.

**[pyarchana.github.io/gopher](https://pyarchana.github.io/gopher/)**

Gopher is three things that used to be three separate servers:

- **fetch**: point it at a GitHub repo and get back a clean Markdown digest: full directory tree, plus the contents of the files that actually matter. Filters out binaries, lock files, `node_modules`, `venv`, and the rest of the noise, then ranks what's left. No README? It builds one for you.
- **cache**: persistent memory across conversations, stored as two plain files you can read yourself: a structured `context.json` and an append-only `diary.md`.
- **digest**: reads a conversation transcript, extracts the facts with a local Ollama model, and merges them into the cache.

Everything runs locally over stdio. Nothing leaves your machine except GitHub API calls.

---

## Tools

| Tool | What it does |
|---|---|
| `fetch_github_repo(repo_url)` | Markdown digest of a public repo, tree plus top files |
| `search_context(query, limit?)` | Find facts whose key or value contains `query` |
| `semantic_search_context(query, limit?)` | Optional. Find facts related in meaning to `query` |
| `update_context(key, value)` | Set a value at a dot path, e.g. `projects.gopher.status` |
| `log_diary(entry, tag?)` | Append a timestamped Markdown entry |
| `digest_transcript(transcript_path)` | Extract facts from a transcript, merge into the store |

Five more cover reading, deleting and previewing. The full reference lives on
[the site](https://pyarchana.github.io/gopher/#tools), which is checked against the
server by `tests/test_docs.py` so the two cannot drift apart.

### Reading memory back

Three ways in, in order of how much they cost you:

```
search_context("deadline")        # you know what, not where
read_context("projects.gopher")   # you know where
read_context()                    # everything, for when the store is small
```

`search_context` is a case-insensitive substring match over key paths and
values. Hits on the key rank above hits on the value, results are capped at
`limit` (20 by default), and the reply says how many matched in total so you
can tell when you are seeing a slice.

It needs no model, no index and no extra dependency, and on a store of a few
hundred facts it is usually enough.

### Searching by meaning

Substring search misses a fact that says "deadline" when you ask for "due
date". `semantic_search_context` ranks facts by meaning instead, using an
embedding model that runs locally in [Ollama](https://ollama.com). It is off by
default. To turn it on, pull a model and name it in `.env`, then restart the
server:

```bash
ollama pull all-minilm
```

```
GOPHER_EMBED_MODEL=all-minilm
```

```
semantic_search_context("due date")
```

Every fact gets a `similarity` score and the closest come first, up to `limit`
(10 by default). There is always a closest fact, even when nothing is related,
so check the score.

The first search embeds the whole store. After that only new and changed facts
are embedded, and deleted ones are dropped. Embeddings are kept in memory until
the server stops and never written to disk. If Ollama is not running or the
model is missing, the tool says so and points back to `search_context`, which
works the same whether this is on or off.

---

## Install

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/pyarchana/gopher.git
cd gopher
uv venv
uv pip install -e ".[dev]"
```

The digest tools additionally need [Ollama](https://ollama.com) running locally with `llama3.2` pulled:

```bash
ollama pull llama3.2
```

Fetch and cache work without it.

---

## Claude Desktop

Add this to `claude_desktop_config.json` (`%APPDATA%\Claude\` on Windows, `~/Library/Application Support/Claude/` on macOS):

```json
{
  "mcpServers": {
    "gopher": {
      "command": "uv",
      "args": ["run", "--no-sync", "--project", "/absolute/path/to/gopher", "gopher"]
    }
  }
}
```

Restart Claude Desktop afterwards.

For Claude Code, register it once and it is available in every session:

```bash
claude mcp add gopher --scope user -- uv run --no-sync --project /absolute/path/to/gopher gopher
```

---

## Configuration

Settings come from a `.env` file in the project root, which the server loads on
startup:

```bash
cp .env.example .env
```

Put your `GITHUB_TOKEN` there rather than in `claude_desktop_config.json`. The
config file gets screenshotted, synced between machines and pasted into issues;
`.env` is gitignored and stays put. Anything set in the client config still wins
if you prefer that route.

| Variable | Default | Purpose |
|---|---|---|
| `GITHUB_TOKEN` | none | Optional. Raises the GitHub rate limit from 60 to 5,000 requests/hour. |
| `GOPHER_DATA_DIR` | `./data` | Where `context.json`, `diary.md`, and `digest_log.md` live. |
| `GOPHER_DIGEST_BUDGET` | `40000` | Maximum characters a repo digest may return. Raise it if your client accepts larger tool results, lower it to save context. |
| `GOPHER_OLLAMA_URL` | `http://localhost:11434/api/generate` | Ollama endpoint. |
| `GOPHER_OLLAMA_MODEL` | `llama3.2` | Model used for fact extraction. |
| `GOPHER_EMBED_MODEL` | none | Optional. Embedding model for `semantic_search_context`, which is off when this is unset. |

---

## Development

For SWOC 2027, see the [open issues](https://github.com/pyarchana/gopher/issues?q=is%3Aissue+is%3Aopen+label%3Aswoc).
[CONTRIBUTING.md](CONTRIBUTING.md) covers setup, tests and opening a pull request.

```bash
uv run pytest
uv run ruff check .
uv run ruff format .
```

CI runs all three on every push and pull request, against Python 3.11 through 3.14.

---

## Changelog

See [CHANGELOG.md](CHANGELOG.md).

---

## License

MIT, see [LICENSE](LICENSE).
