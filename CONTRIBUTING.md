# Contributing to scrapy-context-dev

> **Context.dev supports this work** through its ambassador program. These tools call Context.dev when a page needs a rendered browser, Markdown, or structured extraction. New Context.dev accounts get **25% off for 6 months** with the code `DAVIS25OFF` or [this link](https://link.context.dev/davis-jerry).


Thank you for your interest in contributing!

## Development Setup
```bash
uv venv --python 3.13
uv pip install -e . pytest pytest-asyncio respx ruff mypy bandit build twine
```

## Quality Checks (Required Before PR)
```bash
ruff check src tests
mypy --strict src
bandit -r src -ll
pytest
```

## Guidelines
- Keep changes focused, minimal, and backward compatible.
- Never commit real API keys, tokens, cookies, or live scraped private data.
- Preserve honest HTTP semantics: do not fabricate target HTTP headers or status codes.
- Keep `KEYLESS_LIMIT_REACHED` on the errback path. A rendered page with zero selector matches is the only case that may report an empty extraction from `parse`.
- Disclose AI assistance if used in preparing a pull request.
