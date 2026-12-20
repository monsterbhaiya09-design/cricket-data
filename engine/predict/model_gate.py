"""Weekly champion / challenger check (no API calls).

usage: python model_gate.py --champion MODELS_ROOT --challenger CHALLENGER_ROOT --out gate.json
Both roots use the production layout (men's T20 at the root, other groups in <FG>_<gender>/).
For each group, the evaluation set = decided Cricsheet matches dated AFTER the challenger's trained_until, so neither model has
seen them (the champion is older still). Both models predict each match from its confirmed XIs (no batting order, like
backfill.py); metric = Best XI hits/11 vs the real top-11 scorers. The challenger is promoted only if
  n >= MIN_N matches and mean paired difference > 2 standard errors (i.e. beyond noise).
Otherwise the champion stays. Writes the decision per group to --out (and prints PROMOTE=<groups>).

COMBINED challenger (combined.py, reports/combined_v1; trained weekly by train_combined.py into its own root, release asset
challenger_cmb.tar.gz):  python model_gate.py --champion MODELS_ROOT --combined CMB_ROOT --ledger combined_gate.json
  Each run scores the decided Cricsheet matches dated after BOTH models' trained_until (unseen by either) that are not in the
  ledger yet, and appends them, so the forward sample keeps growing across the weekly retrains. Per match: Best XI hits/11
  (confirmed XIs, no batting order) and XI points (actual points of the 11, C x2 / VC x1.5 = the two highest predicted).
  Decision (pooled over all groups): promote_ready only if n >= CMB_MIN_N AND mean(hits diff) > 2 SE AND mean(XI pts diff) >= 0.
  promote_ready is a flag only: production (models.tar.gz root, predictions.json, the app) is never changed by this script.
"""
import os, sys, json, argparse
import numpy as np, pandas as pd

os.environ['PREDICT_ASOF'] = '1'
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from predict_job import GROUP_DIRS, models_for, archive_names
from backfill import make_fixtures, GROUPS
import archive

MIN_N = 30
CMB_MIN_N = 150


def hits_of(d, best_xi, infer_role, actual):
    d = d.copy()
    d['role'] = [x if isinstance(x, str) else infer_role(row) for x, (_, row) in zip(d.meta_role, d.iterrows())]
    xi = best_xi(d)
    top = set(sorted(actual, key=lambda k: -actual[k])[:11])
    return sum(1 for i in xi if d.at[i, 'player_id'] in top)


def xi_score(d, best_xi, infer_role, actual):
    """(hits/11 vs the real top 11, XI points with C x2 / VC x1.5 = the XI's two highest predicted players)"""
    d = d.copy()
    d['role'] = [x if isinstance(x, str) else infer_role(row) for x, (_, row) in zip(d.meta_role, d.iterrows())]
    xi = best_xi(d)
    top = set(sorted(actual, key=lambda k: -actual[k])[:11])
    pts = [actual.get(d.at[i, 'player_id'], 0.0) for i in xi]   # best_xi returns the XI sorted by exp_pts
    return sum(1 for i in xi if d.at[i, 'player_id'] in top), float(sum(pts) + pts[0] + 0.5 * pts[1])


def trained_until(mdir):
    return json.load(open(os.path.join(mdir, 'meta.json')))['post_reg']['trained_until']


def summarize(entries, min_n=CMB_MIN_N):
    if not entries:
        return dict(n=0)
    dh = np.array([e['cl_h'] - e['ch_h'] for e in entries], float); dx = np.array([e['cl_x'] - e['ch_x'] for e in entries], float)
    n = len(dh); se = float(dh.std(ddof=1) / np.sqrt(n)) if n > 1 else None; sex = float(dx.std(ddof=1) / np.sqrt(n)) if n > 1 else None
    ok = n >= min_n and se is not None and dh.mean() > 2 * se and dx.mean() >= 0
    return dict(n=n, champion_hits=round(float(np.mean([e['ch_h'] for e in entries])), 3),
                challenger_hits=round(float(np.mean([e['cl_h'] for e in entries])), 3), diff_hits=round(float(dh.mean()), 3),
                se_hits=round(se, 3) if se is not None else None, diff_xi_pts=round(float(dx.mean()), 2),
                se_xi_pts=round(sex, 2) if sex is not None else None, promote_ready=bool(ok))


def combined_gate(champion, cmb_root, ledger_path, only=''):
    import features as F
    import lightgbm as lgb, glob
    from live import Predictor, best_xi, infer_role
    try:
        L = json.load(open(ledger_path))
    except Exception:
        L = {}
    L.setdefault('entries', {})
    L.update(rule=f'promote_ready if pooled n>={CMB_MIN_N} unseen forward matches AND hits/11 diff > 2*se AND XI pts diff >= 0 '
                  '(flag only; production unchanged until promoted by hand)', min_n=CMB_MIN_N, challenger='combined_v1 FIELD+ELO+PHASE+TIPS+TIER+C4')
    sty = pd.read_parquet(os.environ['STYLES'])
    names = archive_names(sty)
    runs = {}
    for fg, gender in GROUPS:
        key = f'{fg}_{gender}'
        if (only and key not in only.split(',')) or key == 'MD_female':
            continue
        ch, cl = models_for(champion, fg, gender), models_for(cmb_root, fg, gender)
        if not ch or not cl:
            runs[key] = dict(added=0, why='no champion or combined model'); continue
        try:
            since = max(trained_until(ch), trained_until(cl))
        except Exception as e:
            runs[key] = dict(added=0, why=f'meta missing: {e}'); continue
        d = GROUP_DIRS[fg]
        ctx = pd.read_parquet(f'{d}/ctx.parquet'); ctx['mdate'] = pd.to_datetime(ctx.mdate)
        ctx = ctx[(ctx.gender == gender) & (ctx.mdate > since) & (ctx.result != 'no result')]
        ctx = ctx[~ctx.match_id.astype(str).map(lambda m: f'{key}|{m}' in L['entries'])]
        if not len(ctx):
            runs[key] = dict(added=0, since=since, why='no new unseen decided matches'); continue
        F.configure(fg, gender, d)
        pred = Predictor(ch)
        fx, act, mdate = [], {}, {}
        for r in ctx.itertuples():
            g = pred.fp[pred.fp.match_id == r.match_id].sort_values('order_listed')
            if g.team.nunique() != 2:
                continue
            post, _ = make_fixtures(pred, r, g, fg, gender, names, F)
            fx.append(post); act[post['id']] = dict(zip(g.player_id, g.pts.astype(float))); mdate[post['id']] = (str(r.match_id), str(r.mdate.date()))
        sc = {}
        for name, mdir in (('ch', ch), ('cl', cl)):
            pred.m = {os.path.basename(p)[:-4]: lgb.Booster(model_file=p) for p in glob.glob(os.path.join(mdir, '*.txt'))}
            out = pred.predict(fx)
            sc[name] = {k: xi_score(v, best_xi, infer_role, act[k]) for k, v in out.items() if len(v) >= 20}
        added = 0
        for k in sorted(set(sc['ch']) & set(sc['cl'])):
            mid, md = mdate[k]
            L['entries'][f'{key}|{mid}'] = dict(g=key, date=md, ch_h=sc['ch'][k][0], cl_h=sc['cl'][k][0], ch_x=round(sc['ch'][k][1], 1),
                                                cl_x=round(sc['cl'][k][1], 1), ch_tu=trained_until(ch), cl_tu=trained_until(cl))
            added += 1
        runs[key] = dict(added=added, since=since)
        print('[combined gate]', key, runs[key], flush=True)
        del pred
    E = list(L['entries'].values())
    L['pooled'] = summarize(E)
    L['by_group'] = {g: summarize([e for e in E if e['g'] == g]) for g in sorted({e['g'] for e in E})}
    for v in L['by_group'].values():
        v.pop('promote_ready', None)   # the rule is applied to the pooled sample only
    L['last_run'] = dict(checked_at=archive._iso(archive._now()), groups=runs)
    L['promote_ready'] = bool(L['pooled'].get('promote_ready'))
    json.dump(L, open(ledger_path, 'w'), indent=1)
    print('[combined gate] pooled', json.dumps(L['pooled']))
    print('COMBINED_READY=' + ('1' if L['promote_ready'] else '0'))
    return L


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--champion', required=True); ap.add_argument('--challenger', default=''); ap.add_argument('--out', default='')
    ap.add_argument('--combined', default=''); ap.add_argument('--ledger', default='')
    ap.add_argument('--only', default='')
    a = ap.parse_args()
    if a.combined:
        combined_gate(a.champion, a.combined, a.ledger or 'combined_gate.json', a.only)
        if not a.challenger:
            return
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
