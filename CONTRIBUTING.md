# Contributing

```bash
uv sync --extra faster          # or --extra mlx on Apple Silicon
uv run pytest                   # unit tests; live tests are excluded by default
uv run ruff check . && uv run ruff format --check .
uv run mypy src
```

- Tests marked `live` hit real YouTube and run only with `-m live`.
- Style: ruff (line length 100) and mypy must pass; keep functions small and
  errors user-facing (`UserFacingError` subclasses) without leaking internals.
- **No personal data in fixtures.** Test data, examples and docs use made-up
  names, ids, hosts (`mediascribe.example.com`) and paths (`/path/to/notes`). Never commit
  tokens, cookies or private paths. gitleaks scans every push and pull request
  in CI (`.github/workflows/security.yml`); the repository ships no git hook.
  To catch leaks before they leave your machine, install
  [gitleaks](https://github.com/gitleaks/gitleaks) and add a local pre-commit
  hook yourself, e.g. `.git/hooks/pre-commit` containing
  `exec gitleaks git --pre-commit --staged --redact` (and `chmod +x` it).
- When you add a setting, document it in `docs/configuration.md`
  (`tests/test_docs.py` fails otherwise); a new tool must appear in the README.
- Update `CHANGELOG.md` for user-visible changes.
- Contributions are licensed under Apache-2.0.
