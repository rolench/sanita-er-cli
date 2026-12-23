## Summary

<!-- What does this change and why? Link related issues (Fixes #123). -->

## Checklist

- [ ] Tests added or updated (`uv run pytest`)
- [ ] `uv run ruff format --check src tests && uv run ruff check src tests && uv run mypy` pass
- [ ] User-facing changes documented in `README.md`
- [ ] Whatever changes data goes through a plan and `confirm`, and was not run on the real service
- [ ] New arguments are validated in `validation.py`
- [ ] No personal data in code, fixtures or the description (invented NRE, names, diagnoses)
- [ ] Cookies and session ids are never printed or logged
