# Contributing

Bug reports and pull requests are welcome.

## SWOC 2027

The [SWOC issues](https://github.com/pyarchana/gopher/issues?q=is%3Aissue+is%3Aopen+label%3Aswoc) are labelled
`easy`, `medium` or `hard`. For a first patch, the
[unassigned easy ones](https://github.com/pyarchana/gopher/issues?q=is%3Aissue+is%3Aopen+label%3Aswoc+label%3Aeasy+no%3Aassignee) are a good place to start.

Request one issue at a time. Wait for your current request to be
resolved or your assigned issue to be completed before picking up
another. Posting assignment requests across multiple issues may
result in a block.

Check the comments as well as the assignee. Someone may have picked up
the issue since you opened the page. Leave a comment and wait for it to
be assigned to you before starting. If you have to drop it, a note on
what you got working saves the next person some time.

For a new feature, open an issue first. It is easier to settle what the
tool should return before there is a patch to review.

See the [code of conduct](CODE_OF_CONDUCT.md).

## Setup

Install Python 3.11 or newer, Git and [uv](https://docs.astral.sh/uv/).
[Fork Gopher](https://github.com/pyarchana/gopher/fork) and replace
YOUR_USERNAME below with your GitHub username.

```bash
git clone https://github.com/YOUR_USERNAME/gopher.git
cd gopher
git remote add upstream https://github.com/pyarchana/gopher.git
git switch -c my-first-change
uv venv
uv pip install -e ".[dev]"
```

## Running tests

```bash
uv run pytest
```

If that fails with a file lock on `Scripts/gopher.exe`, you have the server
registered in a running Claude client, which holds the executable open so uv
cannot reinstall over it. Skip the reinstall:

```bash
uv run --no-sync pytest
```

## Pre-commit hook

Optional, and worth it. Runs the same three checks CI runs, before the commit
instead of after the push. Enable it once per clone:

```bash
git config core.hooksPath .githooks
```

It refuses the commit and names the fix if anything fails. `git commit
--no-verify` skips it for one commit.

## Linting

```bash
uv run ruff check .
uv run ruff format --check .
```

CI runs the tests on Python 3.11 through 3.14 and checks lint and formatting,
so it is worth running both locally before opening a pull request.

If formatting fails, run `uv run ruff format .` and review the diff.

## Opening a pull request

Check `git diff --cached` after staging your changes. A real transcript
or a copy of `context.json` makes a poor test fixture. A couple of made-up
facts are usually enough.

Once you have committed the change, push the branch to your fork:

```bash
git push -u origin HEAD
```

Open a pull request against `pyarchana/gopher:main`. Link the issue
with `Closes #123`, substituting the issue number, and say what you ran.
For a docs change, a note that you checked the links or tried the commands
is useful. Push any fixes to the same branch.

## Guidelines

- Keep the sieve logic in the `IGNORED_*` constants at the top of `src/gopher/fetch/sieve.py`
- Rules that promote a file go in `PRIORITY_NAMES`, `PRIORITY_DIRS` or `LANGUAGE_EXTENSIONS`
- Rules that demote one go in `TEST_DIRS`, `VENDOR_DIRS`, `EXAMPLE_DIRS` or `LOCALISABLE_DOCS`
- Measure a scoring change against several real repositories before and after. It is
  easy to talk yourself into a ranking rule that reads well and picks worse files
- Keep the tool interface to a single clean output string, no side effects
