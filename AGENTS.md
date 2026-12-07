# AGENTS.md — scrapy-context-dev

- Keep `scrapy-context-dev` strictly independent from official Context.dev and Scrapy core repositories.
- Always run `ruff check src tests`, `mypy --strict src`, `bandit -r src -ll`, and `pytest` before committing.
- Never forward Scrapy `Cookie`/`Authorization` headers to Context.dev or fabricate target HTTP headers/status codes.
- Never publish to GitHub, TestPyPI, or PyPI without explicit maintainer approval.
