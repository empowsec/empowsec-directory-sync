# Contributing

Thank you for helping improve empowsec-directory-sync. Bug reports, documentation fixes and pull
requests are welcome. Security problems go to support@empowsec.com, never to a public issue (see
[SECURITY.md](SECURITY.md)).

## Ground rules

- The tool calls only Company API operations of the public
  [OpenAPI description](https://app.empowsec.com/docs/api/openapi.yaml), copied to
  `spec/empowsec-api.yaml`, through the [EmpowSec Python client](https://github.com/empowsec/empowsec-python).
  The operations it uses are listed in `src/empowsec_directory_sync/api_usage.py`.
- Safety first: a change must not make removals more likely by default. Removals stay behind
  `--allow-removals`, the ownership rule and the removal limits, and nothing is changed when the
  directory read is incomplete.
- Directory access stays read-only and least-privilege.
- Tests never reach the network: respx fakes answer for the EmpowSec API, Microsoft Graph and Google.
  Use `example.com` addresses and fake names ("Jane Example") in tests, examples and issues.
- Never put real credentials, tenant IDs or personal data in code, tests, fixtures or issues.
- ASCII source, LF line endings, Python 3.10 compatibility.

## Set up

```bash
python -m venv .venv
. .venv/bin/activate              # Windows: .venv\Scripts\activate
python -m pip install --upgrade pip
pip install "empowsec @ git+https://github.com/empowsec/empowsec-python@v0.1.0"
pip install -e . --group dev      # needs pip 25.1+
```

## Checks (the same as CI)

```bash
ruff check .
ruff format --check .
mypy
pytest --cov
python -m build && twine check dist/*
docker build .                    # optional
```

## When the API changes

1. Refresh the description: `python scripts/update_spec.py`.
2. `pytest tests/test_spec.py` shows whether an operation the tool uses, or an answer the fake
   gives, no longer matches the description.
3. Note user-visible changes in `CHANGELOG.md`.

## Pull requests

Keep them focused, describe the user-visible change, and make sure the checks pass. By contributing
you agree that your contribution is licensed under the [MIT License](LICENSE).
