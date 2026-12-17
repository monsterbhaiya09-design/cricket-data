# cricket-data

Open data pipeline that builds a compact offline cricket stats database (SQLite) from public ball-by-ball data and publishes it daily.

- Release [`data-latest`](https://github.com/monsterbhaiya09-design/cricket-data/releases/tag/data-latest):
  - `version.json` — current data version, latest match date, size and SHA-256 of `app.db.gz`
  - `app.db.gz` — gzipped SQLite stats database
  - `matches.parquet`, `match_players.parquet`, `deliveries.parquet` — base tables for incremental daily runs
- Workflow `.github/workflows/daily.yml` runs every day at 06:00 IST: downloads Cricsheet's "recently added" matches, merges them, rebuilds the tables and re-publishes. `app.db.gz` / `version.json` only change when the data changes.

Pipeline: `engine/ingest.py` → `engine/update.py` → `engine/stats.py` → `engine/normalise.py` → `engine/matchups.py` → `engine/export_app.py` → `engine/publish_version.py`.

## Predictions (fantasy points)

- `predictions.json` on the same release: upcoming men's T20 matches (T20I + IPL/BBL/PSL/CPL/SA20/ILT20/MLC/BPL/LPL/Blast/Super Smash, next ~3 days) with per-player expected Dream11 (classic T20) points, chance of 50+ points, Best XI with captain/vice-captain and the top factors behind each number.
- Code: `engine/predict/` (point-in-time features → LightGBM, retrained weekly; fixtures, squads, toss from CricketData.org). Daily run inside `daily.yml`; `predict_refresh.yml` re-checks squads and the toss/playing XI on match days (every 30 min, no API calls unless a match is close).
- Needs the repository secret `CRICKETDATA_API_KEY` (free CricketData.org key, ~100 credits/day; the jobs stay under 88). Without it nothing breaks: no API calls are made, and only fixtures typed into `engine/predict/manual_fixtures.json` (official schedule; squads = each team's recent XIs) are predicted. Manual entries are dropped automatically when the API lists the same match.
- Walk-forward backtest (last 1,000 men's T20 matches, post-toss): Best XI hits 6.5 of the actual top 11 (random 5.4), actual top scorer among our top-3 captain picks 33%. Fantasy points are very noisy: this is information, not betting advice.

## Credits and licences

- Ball-by-ball match data: [Cricsheet](https://cricsheet.org), made available under the [Open Data Commons Attribution License (ODC-By) v1.0](https://opendatacommons.org/licenses/by/1-0/). Player register: Cricsheet `people.csv`.
- Batting hand and bowling style (`data/static/player_styles.parquet`): [Wikipedia](https://en.wikipedia.org) player infoboxes via Wikidata, licensed [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Derived style data is shared under the same licence.
- Fixtures, squads and toss: [CricketData.org](https://cricketdata.org) API.
- `data/afg`, `data/afg2`: older Cricsheet releases (Internet Archive snapshots) for Afghanistan matches that Cricsheet currently withholds; Afghanistan matches after Oct 2023 are missing.

This is an independent project, not affiliated with Cricsheet, Wikipedia, ICC or any board.
