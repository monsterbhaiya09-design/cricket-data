"""Backfilled predictions for recent finished matches that have no live (pre-start) snapshot.

usage: python backfill.py --models MODELS_ROOT --since YYYY-MM-DD --out pred_backfill.json [--archive pred_archive.json] [--until D]
MODELS_ROOT must hold models trained ONLY on matches before --since (train.py with TRAIN_UNTIL=--since; layout like
production: men's T20 at the root, other groups in <FG>_<gender>/). Features for each match use only data strictly
before its date (same point-in-time code as production), and the confirmed XIs (known at the toss) are the candidates,
WITHOUT the batting order. A pre-toss (recent-XI pool) Best XI is stored too ('pre') to measure that variant as well.
Every entry is labelled kind='backfill' ("Backfilled (match ke baad banaya, sirf pre-match data se)").
No API calls.
"""
import os, sys, json, argparse, hashlib, datetime as dt
import pandas as pd

os.environ['PREDICT_ASOF'] = '1'     # Predictor: keep the real (past) match date instead of moving it after the data
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import archive
from predict_job import GROUP_DIRS, models_for, output_match, archive_names, short_name

GROUPS = [('T20', 'male'), ('T20', 'female'), ('OD', 'male'), ('OD', 'female'), ('MD', 'male'), ('MD', 'female')]
FMT_CODE = {('T20', 'international'): 'T20I', ('T20', 'club'): 'T20', ('OD', 'international'): 'ODI', ('OD', 'club'): 'LISTA',
            ('MD', 'international'): 'TEST', ('MD', 'club'): 'FC'}


def make_fixtures(pred, r, g, fg, gender, names, F):
    """post (real XIs, no batting order) and pre (recent-XI pools) fixtures for a Cricsheet ctx row r; g = its fp rows."""
    teams = [r.team1, r.team2]
    tt = r.team_type
    base = dict(name=f'{r.team1} vs {r.team2}, {r.event}', series=r.event, start=r.mdate.strftime('%Y-%m-%dT00:00:00'),
                venue_raw=(r.venue_key or '').split('|')[0].title() or None, venue_key=r.venue_key, api_teams=teams, teams=teams,
                fmt=FMT_CODE[(fg, tt)], target_fmt=FMT_CODE[(fg, tt)], fg=fg, src_fg=fg, proxy=False, gender=gender,
                team_type=tt, event=r.event, tier=F.tier(r.event, tt, r.team1, r.team2),
                toss=dict(winner=r.toss_winner_c, choice='bat' if r.toss_decision == 'bat' else 'bowl') if isinstance(r.toss_winner_c, str) else None,
                team_short={t: short_name(t) for t in teams}, match_started=False)
    post = dict(base, id=f'cs-{r.match_id}', lineup='confirmed', variant='post', xi_ordered=False,
                players={t: [{'pid': p, 'name': names.get(p, p)} for p in g[g.team == t].player_id] for t in teams})
    pre = dict(base, id=f'cs-{r.match_id}|pre', lineup='recent', variant='pre', xi_ordered=False,
               players={t: [{'pid': p, 'name': names.get(p, p)} for p in pred.recent_pool(t, r.mdate)] for t in teams})
    if any(len(pre['players'][t]) == 0 for t in teams):
        pre = None
    return post, pre


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--models', required=True); ap.add_argument('--since', required=True); ap.add_argument('--until', default='2100-01-01')
    ap.add_argument('--out', required=True); ap.add_argument('--archive', default='')
    ap.add_argument('--only', default='', help='comma list of groups e.g. T20_male (testing)')
    ap.add_argument('--limit', type=int, default=0)
    a = ap.parse_args()
    import features as F
    from live import Predictor, best_xi, infer_role
    import combos as CB
    sty = pd.read_parquet(os.environ['STYLES'])
    names = archive_names(sty)
    live_keys = []
    if a.archive and os.path.exists(a.archive):
        for v in json.load(open(a.archive)).get('matches', {}).values():
            if v.get('kind') != 'backfill':
                live_keys.append((frozenset(x['name'] for x in v['teams']), archive._ts(v['start'])))
    try:
        out = json.load(open(a.out))
        if out.get('schema') != archive.SCHEMA:
            raise ValueError('old schema')
    except Exception:
        out = {'schema': archive.SCHEMA, 'matches': {}}
    now = archive._now()
    log = []
    for fg, gender in GROUPS:
        key = f'{fg}_{gender}'
        if a.only and key not in a.only.split(','):
            continue
        d = GROUP_DIRS[fg]
        ctx = pd.read_parquet(f'{d}/ctx.parquet'); ctx['mdate'] = pd.to_datetime(ctx.mdate)
        ctx = ctx[(ctx.gender == gender) & (ctx.mdate >= a.since) & (ctx.mdate < a.until) & (ctx.result != 'no result')]
        todo = []
        for r in ctx.itertuples():
            k = frozenset([r.team1, r.team2])
            if any(k == k2 and s2 and abs((s2.date() - r.mdate.date()).days) <= 1 for k2, s2 in live_keys):
                log.append(f'{key} {r.mdate.date()} {r.team1} v {r.team2}: live snapshot exists - skipped'); continue
            if f'cs-{r.match_id}' in out['matches']:
                continue
            todo.append(r)
        if a.limit:
            todo = todo[:a.limit]
        if not todo:
            print(f'[{key}] nothing to backfill'); continue
        mdir = models_for(a.models, fg, gender)
        if mdir is None:
            print(f'[{key}] no backfill models - {len(todo)} matches skipped'); continue
        F.configure(fg, gender, d)
        pred = Predictor(mdir)
        fp = pred.fp
        print(f'[{key}] {len(todo)} matches, models {mdir}', flush=True)
        fixtures, meta = [], {}
        for r in todo:
            g = fp[fp.match_id == r.match_id].sort_values('order_listed')
            if g.team.nunique() != 2:
                continue
            post, pre = make_fixtures(pred, r, g, fg, gender, names, F)
            fixtures += [post] + ([pre] if pre else [])
            meta[post['id']] = (r, pre is not None)
        res = pred.predict(fixtures)
        for f in fixtures:
            if f['variant'] != 'post':
                continue
            r, has_pre = meta[f['id']]
            outs = {}
            for ff in [f] + ([x for x in fixtures if x['id'] == f['id'] + '|pre'] if has_pre else []):
                try:
                    m = output_match(ff, res.get(ff['id']), pred, sty, CB, best_xi, infer_role, key, {})
                except Exception as e:
                    print('output failed', ff['name'], ff['variant'], type(e).__name__, e); m = None
                if m is not None:
                    m['start'] = f['start'] + 'Z'; m['id'] = f['id']
                    outs[ff['variant']] = m
            if 'post' not in outs:
                continue
            e = archive.entry(outs['post'], 'backfill', now)
            if 'pre' in outs:
                e['v']['pre'] = archive.snap_of(outs['pre'], now)
            e['cs_mid'] = str(r.match_id)
            e['bf'] = dict(made=archive._iso(now), models_trained_before=a.since,
                           note='lineup ke baad = real playing XIs (toss par pata hote hain), batting order nahi; '
                                'lineup se pehle = har team ki pichhli 5 XIs ka pool')
            out['matches'][e['id']] = e
            log.append(f'{key} {r.mdate.date()} {f["name"]}: ok ({"+".join(sorted(outs))})')
        del pred
    out['updated'] = archive._iso(now)
    out['since'] = a.since
    json.dump(out, open(a.out, 'w'), separators=(',', ':'), ensure_ascii=False)
    print('\n'.join(log))
    print(f'backfill: {len(out["matches"])} entries in {a.out}')


if __name__ == '__main__':
    main()
