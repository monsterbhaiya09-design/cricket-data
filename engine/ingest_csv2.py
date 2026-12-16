"""Cricsheet CSV2 (Ashwin format) zip -> parquet, only matches not already present and involving Afghanistan.
Usage: python ingest_csv2.py <zip> <outdir> <existing_matches.parquet>...
"""
import sys, zipfile, csv, io, os, duckdb
import pyarrow as pa, pyarrow.parquet as pq
ZIP, OUT, *EXIST = sys.argv[1:]
os.makedirs(OUT, exist_ok=True)
have = set()
for e in EXIST:
    have |= set(r[0] for r in duckdb.sql(f"select match_id from '{e}'").fetchall())
z = zipfile.ZipFile(ZIP)
names = z.namelist()
ids = sorted({os.path.basename(n).split('_')[0].replace('.csv', '') for n in names if n.endswith('.csv') and not n.endswith('README.txt')})
M, P, D = [], [], []
BOWLER_KINDS = None
for mid in ids:
    if mid in have or f'{mid}_info.csv' not in names:
        continue
    info = {}; teams = []; players = []; reg = {}; dates = []
    for row in csv.reader(io.TextIOWrapper(z.open(f'{mid}_info.csv'), 'utf-8')):
        if len(row) < 3: continue
        k = row[1]
        if k == 'team': teams.append(row[2])
        elif k == 'date': dates.append(row[2])
        elif k == 'player': players.append((row[2], row[3]))
        elif k == 'registry' and row[2] == 'people': reg[row[3]] = row[4]
        elif k not in info: info[k] = row[2] if len(row) == 3 else row[2:]
    if 'Afghanistan' not in teams:
        continue
    pid = lambda n: reg.get(n, n)
    outcome_by = {}
    if 'winner_runs' in info: outcome_by['runs'] = int(info['winner_runs'])
    if 'winner_wickets' in info: outcome_by['wickets'] = int(info['winner_wickets'])
    M.append(dict(match_id=mid, date=dates[0].replace('/','-') if dates else None, season=str(info.get('season')), match_type=info.get('match_type'),
        gender=info.get('gender'), team_type=info.get('team_type', 'international'), event=info.get('event'), event_match=str(info.get('match_number', '')),
        venue=info.get('venue'), venue_id=None, city=info.get('city'), team1=teams[0], team2=teams[1] if len(teams) > 1 else None,
        toss_winner=info.get('toss_winner'), toss_decision=info.get('toss_decision'), winner=info.get('winner'),
        result=info.get('outcome', 'win' if info.get('winner') else None), win_by_runs=outcome_by.get('runs'), win_by_wickets=outcome_by.get('wickets'),
        method=info.get('method'), overs=20, player_of_match=pid(info['player_of_match']) if isinstance(info.get('player_of_match'), str) else ''))
    for i, (t, p) in enumerate(players):
        P.append(dict(match_id=mid, team=t, player_id=pid(p), player_name=p, order_listed=i))
    seq = {}; legal = {}
    for r in csv.DictReader(io.TextIOWrapper(z.open(f'{mid}.csv'), 'utf-8')):
        inn = int(r['innings'])
        if inn > 2 and M[-1]['match_type'] in ('T20', 'IT20', 'ODI'):
            continue  # super overs
        ov, _ = r['ball'].split('.')
        seq[inn] = seq.get(inn, 0) + 1
        iv = lambda k: int(r[k]) if r.get(k) not in (None, '') else 0
        w, nb = iv('wides'), iv('noballs')
        key = (inn, ov); legal[key] = legal.get(key, 0) + (0 if (w or nb) else 1)
        D.append(dict(match_id=mid, innings=inn, super_over=False, batting_team=r['batting_team'], bowling_team=r['bowling_team'],
            over=int(ov), ball_seq=seq[inn], legal_ball_in_over=legal[key], batter_id=pid(r['striker']), bowler_id=pid(r['bowler']),
            non_striker_id=pid(r['non_striker']), runs_batter=iv('runs_off_bat'), runs_extras=iv('extras'), runs_total=iv('runs_off_bat') + iv('extras'),
            wides=w, noballs=nb, byes=iv('byes'), legbyes=iv('legbyes'), penalty=iv('penalty'),
            wicket_kind=r['wicket_type'] or None, player_out_id=pid(r['player_dismissed']) if r['player_dismissed'] else None, fielder_ids=None,
            wicket2_kind=r.get('other_wicket_type') or None, player2_out_id=pid(r['other_player_dismissed']) if r.get('other_player_dismissed') else None))
S, I, B = pa.string(), pa.int32(), pa.bool_()
DS = pa.schema([('match_id', S), ('innings', I), ('super_over', B), ('batting_team', S), ('bowling_team', S), ('over', I), ('ball_seq', I), ('legal_ball_in_over', I),
    ('batter_id', S), ('bowler_id', S), ('non_striker_id', S), ('runs_batter', I), ('runs_extras', I), ('runs_total', I), ('wides', I), ('noballs', I), ('byes', I),
    ('legbyes', I), ('penalty', I), ('wicket_kind', S), ('player_out_id', S), ('fielder_ids', S), ('wicket2_kind', S), ('player2_out_id', S)])
pq.write_table(pa.Table.from_pylist(D, schema=DS), f'{OUT}/deliveries.parquet')
pq.write_table(pa.Table.from_pylist(M), f'{OUT}/matches.parquet')
pq.write_table(pa.Table.from_pylist(P), f'{OUT}/match_players.parquet')
print('done', len(M), len(D))
