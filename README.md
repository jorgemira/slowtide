# Slowtide

A calm, self-hosted tracker for weight, intermittent fasting, food and exercise. It is built for phones,
runs happily on a Raspberry Pi, and never turns logging into a chore.

- **Any depth, any day.** One tap, ten seconds, or full detail. Blank means *unknown*, never "failed".
- **Any past day.** Edit or bulk-fill earlier days. Every change is logged and can be undone.
- **Works offline.** Entries queue on the phone and sync exactly once when the server is reachable.
- **Honest numbers.** A trend without lag, cautious projections with a range, and silence when there is too little data.
- **A time machine.** Drag back to any day and see what the forecast said then, what happened, and how often it was right.
- **Noise explained.** Every weigh-in is judged against your own earlier swings, not a textbook's.
- **Recommendations without AI.** Dozens of local checks, each with its evidence and confidence, and an arbiter that puts
  safety first, never contradicts itself and says at most three things a week.
- **Plans that change.** Dated phases, including maintenance breaks, so past weeks keep the plan they had.
- **Your data.** Weight import (CSV, Monitor Your Weight, Health Connect), full export, verified nightly backups.

## Stack

Django 6, Django REST Framework with an OpenAPI schema, SQLite in WAL mode, HTMX, Alpine, Tailwind and ECharts.
Typed with ty, linted with ruff, tested with pytest. Strict Content-Security-Policy and no third-party requests.

## Development

```bash
uv sync
export SLOWTIDE_DEBUG=1
uv run python manage.py migrate
uv run python manage.py seed_demo      # invented data, login demo / demo
uv run python manage.py runserver

uv run ruff check . && uv run ruff format --check . && uv run ty check && uv run pytest
```

The built CSS and JavaScript are committed, so the server does not need Node. To change them:
`cd frontend && npm ci && npm run build`.

## Deployment

See [deploy/README.md](deploy/README.md).

## Licence

MIT. The bundled Outfit font is licensed under the SIL Open Font License 1.1.
