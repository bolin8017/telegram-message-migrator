# Contributing

Thanks for your interest in contributing!

The hosted instance is at <https://tgmigrate.com>. Please don't load-test it — use a local copy or your own deployment for stress testing.

## Setup

```bash
git clone https://github.com/<your-username>/telegram-message-migrator.git
cd telegram-message-migrator
python -m venv venv && source venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env   # fill in your Telegram API credentials
```

Get API credentials at [my.telegram.org](https://my.telegram.org/apps).

## Development

```bash
make dev      # install with dev tools
make run      # start on port 8000
make test     # run tests
make lint     # run linter
make format   # auto-format code
```

## Dependencies

Python dependencies are declared in `pyproject.toml` and pinned, with hashes, in `uv.lock`. CI and the Docker image install from the lock file. After adding or changing a dependency run `make lock` ([uv](https://docs.astral.sh/uv/) required) and commit the updated `uv.lock`; CI fails if it is out of date. Frontend dependencies are pinned in `frontend/package-lock.json` and installed with `npm ci`.

## Code Standards

- Python 3.11+, type hints encouraged
- Lint with `ruff`, format with `ruff format`
- Relative imports within `app/` package
- Pydantic models for request/response schemas
- Route modules in `app/routes/` — one file per domain

## Git Conventions

- [Conventional Commits](https://www.conventionalcommits.org/) 1.0.0
- Branch naming: `<type>/<short-description>` (e.g. `feat/live-mode`)
- PR against `main`, squash merge, delete branch after merge
- Never commit `.env`, `.session` files, or secrets

## PR Checklist

- [ ] `make lint` and `make frontend-lint` pass
- [ ] `make test` and `make frontend-test` pass
- [ ] CLAUDE.md / README.md updated if needed
- [ ] No secrets committed

## Architecture

See [CLAUDE.md](CLAUDE.md) for project structure, key constraints, and coding standards.
