"""Weekly champion / challenger check (no API calls).

usage: python model_gate.py --champion MODELS_ROOT --challenger CHALLENGER_ROOT --out gate.json
Both roots use the production layout (men's T20 at the root, other groups in <FG>_<gender>/).
For each group, the evaluation set = decided Cricsheet matches dated AFTER the challenger's trained_until, so neither model has
seen them (the champion is older still). Both models predict each match from its confirmed XIs (no batting order, like
backfill.py); metric = Best XI hits/11 vs the real top-11 scorers. The challenger is promoted only if
  n >= MIN_N matches and mean paired difference > 2 standard errors (i.e. beyond noise).
Otherwise the champion stays. Writes the decision per group to --out (and prints PROMOTE=<groups>).
"""
import os, sys, json, argparse
import numpy as np, pandas as pd

os.environ['PREDICT_ASOF'] = '1'
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from predict_job import GROUP_DIRS, models_for, archive_names
from backfill import make_fixtures, GROUPS
import archive

MIN_N = 30


def hits_of(d, best_xi, infer_role, actual):
    d = d.copy()
    d['role'] = [x if isinstance(x, str) else infer_role(row) for x, (_, row) in zip(d.meta_role, d.iterrows())]
    xi = best_xi(d)
    top = set(sorted(actual, key=lambda k: -actual[k])[:11])
    return sum(1 for i in xi if d.at[i, 'player_id'] in top)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--champion', required=True); ap.add_argument('--challenger', required=True); ap.add_argument('--out', required=True)
    ap.add_argument('--only', default='')
    a = ap.parse_args()
    import features as F
    import lightgbm as lgb, glob
    from live import Predictor, best_xi, infer_role
    sty = pd.read_parquet(os.environ['STYLES'])
    names = archive_names(sty)
    res = {'checked_at': archive._iso(archive._now()), 'min_n': MIN_N, 'rule': 'promote if n>=30 and diff > 2*se', 'groups': {}}
    promote = []
    for fg, gender in GROUPS:
        key = f'{fg}_{gender}'
        if a.only and key not in a.only.split(','):
            continue
        ch, cl = models_for(a.champion, fg, gender), models_for(a.challenger, fg, gender)
        if not ch or not cl or (key == 'MD_female'):
            res['groups'][key] = dict(decision='skip', why='no champion or challenger model'); continue
        try:
            since = json.load(open(os.path.join(cl, 'meta.json')))['post_reg']['trained_until']
        except Exception:
            res['groups'][key] = dict(decision='skip', why='challenger meta missing'); continue
        d = GROUP_DIRS[fg]
        ctx = pd.read_parquet(f'{d}/ctx.parquet'); ctx['mdate'] = pd.to_datetime(ctx.mdate)
        ctx = ctx[(ctx.gender == gender) & (ctx.mdate > since) & (ctx.result != 'no result')]
        if len(ctx) < 5:
            res['groups'][key] = dict(decision='keep', n=len(ctx), why=f'only {len(ctx)} unseen matches since {since}'); continue
        F.configure(fg, gender, d)
        pred = Predictor(ch)
        fp = pred.fp
        fx, act = [], {}
        for r in ctx.itertuples():
            g = fp[fp.match_id == r.match_id].sort_values('order_listed')
            if g.team.nunique() != 2:
                continue
            post, _ = make_fixtures(pred, r, g, fg, gender, names, F)
            fx.append(post); act[post['id']] = dict(zip(g.player_id, g.pts.astype(float)))
        h = {}
        for name, mdir in (('champion', ch), ('challenger', cl)):
            pred.m = {os.path.basename(p)[:-4]: lgb.Booster(model_file=p) for p in glob.glob(os.path.join(mdir, '*.txt'))}
            out = pred.predict(fx)
            h[name] = {k: hits_of(v, best_xi, infer_role, act[k]) for k, v in out.items() if len(v)}
        ids = sorted(set(h['champion']) & set(h['challenger']))
        diff = np.array([h['challenger'][i] - h['champion'][i] for i in ids], float)
        n = len(diff)
        se = float(diff.std(ddof=1) / np.sqrt(n)) if n > 1 else None
        md = float(diff.mean()) if n else 0.0
        ok = n >= MIN_N and se is not None and md > 2 * se
        res['groups'][key] = dict(decision='promote' if ok else 'keep', n=n, since=since,
                                  champion=round(float(np.mean([h['champion'][i] for i in ids])), 2) if n else None,
                                  challenger=round(float(np.mean([h['challenger'][i] for i in ids])), 2) if n else None,
                                  diff=round(md, 3), se=round(se, 3) if se is not None else None,
                                  why='beats champion beyond noise' if ok else ('too few unseen matches' if n < MIN_N else 'not better beyond noise'))
        if ok:
            promote.append(key)
        print(key, res['groups'][key], flush=True)
        del pred
    res['promote'] = promote
    json.dump(res, open(a.out, 'w'), indent=1)
    print('PROMOTE=' + ','.join(promote))


if __name__ == '__main__':
    main()
