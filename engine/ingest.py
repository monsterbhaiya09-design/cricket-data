"""Cricsheet JSON -> Parquet tables (matches, match_players, deliveries).
Usage: python ingest.py <zip> <outdir>
Data: Cricsheet (cricsheet.org), Open Data Commons Attribution License.
"""
import sys, json, zipfile, os
from multiprocessing import Pool
import pyarrow as pa, pyarrow.parquet as pq

ZIP = sys.argv[1]
OUT = sys.argv[2]
os.makedirs(OUT, exist_ok=True)


def parse(name):
    with zipfile.ZipFile(ZIP) as z:
        d = json.loads(z.read(name))
    mid = os.path.basename(name).replace('.json', '')
    info = d['info']
    reg = info.get('registry', {}).get('people', {})
    venues_reg = info.get('registry', {}).get('venues', {})
    pid = lambda n: reg.get(n, n)
    teams = info.get('teams', [])
    out = info.get('outcome', {})
    by = out.get('by', {})
    toss = info.get('toss', {})
    ev = info.get('event', {})
    m = dict(
        match_id=mid,
        date=info.get('dates', [None])[0],
        season=str(info.get('season')),
        match_type=info.get('match_type'),
        gender=info.get('gender'),
        team_type=info.get('team_type'),
        event=ev.get('name'),
        event_match=str(ev.get('match_number', ev.get('stage', ''))),
        venue=info.get('venue'),
        venue_id=venues_reg.get(info.get('venue')),
        city=info.get('city'),
        team1=teams[0] if teams else None,
        team2=teams[1] if len(teams) > 1 else None,
        toss_winner=toss.get('winner'),
        toss_decision=toss.get('decision'),
        winner=out.get('winner'),
        result=out.get('result', 'win' if out.get('winner') else None),
        win_by_runs=by.get('runs'),
        win_by_wickets=by.get('wickets'),
        method=out.get('method'),
        overs=info.get('overs'),
        player_of_match=','.join(pid(p) for p in info.get('player_of_match', [])),
    )
    players = []
    for team, plist in info.get('players', {}).items():
        for i, p in enumerate(plist):
            players.append(dict(match_id=mid, team=team, player_id=pid(p), player_name=p, order_listed=i))
    dels = []
    for inn_no, inn in enumerate(d.get('innings', []), 1):
        bat = inn.get('team')
        bowl = next((t for t in teams if t != bat), None)
        so = bool(inn.get('super_over', False))
        ball_seq = 0
        for ov in inn.get('overs', []):
            legal = 0
            for dl in ov.get('deliveries', []):
                ball_seq += 1
                ex = dl.get('extras', {})
                r = dl['runs']
                wides = ex.get('wides', 0); nb = ex.get('noballs', 0)
                if not wides and not nb:
                    legal += 1
                w = dl.get('wickets', [])
                base = dict(
                    match_id=mid, innings=inn_no, super_over=so, batting_team=bat, bowling_team=bowl,
                    over=ov['over'], ball_seq=ball_seq, legal_ball_in_over=legal,
                    batter_id=pid(dl['batter']), bowler_id=pid(dl['bowler']), non_striker_id=pid(dl['non_striker']),
                    runs_batter=r.get('batter', 0), runs_extras=r.get('extras', 0), runs_total=r.get('total', 0),
                    wides=wides, noballs=nb, byes=ex.get('byes', 0), legbyes=ex.get('legbyes', 0), penalty=ex.get('penalty', 0),
                    wicket_kind=None, player_out_id=None, fielder_ids=None, wicket2_kind=None, player2_out_id=None,
                )
                if w:
                    base['wicket_kind'] = w[0].get('kind')
                    base['player_out_id'] = pid(w[0].get('player_out'))
                    base['fielder_ids'] = ','.join(pid(f.get('name', '')) for f in w[0].get('fielders', []) if f.get('name'))
                    if len(w) > 1:
                        base['wicket2_kind'] = w[1].get('kind')
                        base['player2_out_id'] = pid(w[1].get('player_out'))
                dels.append(base)
    return m, players, dels


if __name__ == '__main__':
    with zipfile.ZipFile(ZIP) as z:
        names = [n for n in z.namelist() if n.endswith('.json')]
    print('files', len(names), flush=True)
    M, P = [], []
    writer = None
    buf = []
    S, I, B = pa.string(), pa.int32(), pa.bool_()
    DSCHEMA = pa.schema([('match_id', S), ('innings', I), ('super_over', B), ('batting_team', S), ('bowling_team', S),
        ('over', I), ('ball_seq', I), ('legal_ball_in_over', I), ('batter_id', S), ('bowler_id', S), ('non_striker_id', S),
        ('runs_batter', I), ('runs_extras', I), ('runs_total', I), ('wides', I), ('noballs', I), ('byes', I), ('legbyes', I),
        ('penalty', I), ('wicket_kind', S), ('player_out_id', S), ('fielder_ids', S), ('wicket2_kind', S), ('player2_out_id', S)])
    def flush():
        global writer
        if not buf:
            return
        t = pa.Table.from_pylist(buf, schema=DSCHEMA)
        if writer is None:
            writer = pq.ParquetWriter(f'{OUT}/deliveries.parquet', DSCHEMA)
        writer.write_table(t)
        buf.clear()
    with Pool(2) as pool:
        for i, (m, p, d) in enumerate(pool.imap_unordered(parse, names, chunksize=50)):
            M.append(m); P.extend(p); buf.extend(d)
            if len(buf) > 500000:
                flush()
            if i % 2000 == 0:
                print(i, flush=True)
    flush()
    writer.close()
    pq.write_table(pa.Table.from_pylist(M), f'{OUT}/matches.parquet')
    pq.write_table(pa.Table.from_pylist(P), f'{OUT}/match_players.parquet')
    print('done', len(M), len(P), flush=True)
