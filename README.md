# cricket-data

Open data pipeline that builds a compact offline cricket stats database (SQLite) from public ball-by-ball data and publishes it daily.

- Release [`data-latest`](https://github.com/monsterbhaiya09-design/cricket-data/releases/tag/data-latest):
  - `version.json` — current data version, latest match date, size and SHA-256 of `app.db.gz`
  - `app.db.gz` — gzipped SQLite stats database
  - `matches.parquet`, `match_players.parquet`, `deliveries.parquet` — base tables for incremental daily runs
- Workflow `.github/workflows/daily.yml` runs every day at 06:00 IST: downloads Cricsheet's "recently added" matches, merges them, rebuilds the tables and re-publishes. `app.db.gz` / `version.json` only change when the data changes.

Pipeline: `engine/ingest.py` → `engine/update.py` → `engine/stats.py` → `engine/normalise.py` → `engine/matchups.py` → `engine/export_app.py` → `engine/publish_version.py`.

## Credits and licences

- Ball-by-ball match data: [Cricsheet](https://cricsheet.org), made available under the [Open Data Commons Attribution License (ODC-By) v1.0](https://opendatacommons.org/licenses/by/1-0/). Player register: Cricsheet `people.csv`.
- Batting hand and bowling style (`data/static/player_styles.parquet`): [Wikipedia](https://en.wikipedia.org) player infoboxes via Wikidata, licensed [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Derived style data is shared under the same licence.
- `data/afg`, `data/afg2`: older Cricsheet releases (Internet Archive snapshots) for Afghanistan matches that Cricsheet currently withholds; Afghanistan matches after Oct 2023 are missing.

This is an independent project, not affiliated with Cricsheet, Wikipedia, ICC or any board.
