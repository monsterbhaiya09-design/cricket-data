"""Models + metrics for the prediction lab.
  baselines: form10, career, weighted formula (transparent)
  LightGBM regression (expected fantasy pts) + classifier (P(50+ pts) = "chance to perform")
"""
import numpy as np, pandas as pd, lightgbm as lgb
from scipy.stats import spearmanr
from common import feats

PARAMS = dict(n_estimators=350, learning_rate=0.04, num_leaves=31, min_child_samples=200, subsample=0.8,
              subsample_freq=1, colsample_bytree=0.7, reg_lambda=2.0, n_jobs=2, verbose=-1)
PERF = 50  # "performed" = 50+ Dream11 points (incl. +4 for playing)


def formula(df, variant):
    """Transparent weighted baseline. Weights chosen by hand (not fitted):
       40% recency-weighted form + 30% career + 15% competition record + 15% last-365-day form,
       + half of the (shrunk) venue and opposition deltas; pre-toss: x chance of playing (sel5)."""
    c = df.career_pts
    e = (0.40 * df.form_ewm.fillna(c) + 0.30 * c + 0.15 * df.ev_pts.fillna(c) + 0.15 * df.form365.fillna(c)
         + 0.5 * df.ven_pts_delta.fillna(0) + 0.5 * df.opp_pts_delta.fillna(0))
    if variant == 'pre':
        e = e * df.sel5.clip(0.05, 1)
    return e


def baselines(df, variant):
    out = {'formula': formula(df, variant)}
    f10 = df.form10.fillna(df.career_pts); car = df.career_pts
    if variant == 'pre':
        f10 = f10 * df.sel5; car = car * df.sel5
    out['form10'] = f10; out['career'] = car
    return out


def fit(train, variant, target='pts', kind='reg', features=None):
    f = features or feats(variant)
    X = train[f].astype(float)
    if kind == 'reg':
        m = lgb.LGBMRegressor(**PARAMS)
        m.fit(X, train[target].astype(float))
    else:
        m = lgb.LGBMClassifier(**PARAMS)
        m.fit(X, (train['pts'] >= PERF).astype(int))
    m.feat_ = f
    return m


def predict(m, df, kind='reg'):
    X = df[m.feat_].astype(float)
    return m.predict(X) if kind == 'reg' else m.predict_proba(X)[:, 1]


def best_xi(g, col, max_per_team=7):
    g = g.sort_values(col, ascending=False)
    pick, cnt = [], {}
    for idx, t in zip(g.index, g.team):
        if cnt.get(t, 0) < max_per_team:
            pick.append(idx); cnt[t] = cnt.get(t, 0) + 1
        if len(pick) == 11:
            break
    return pick


def match_metrics(df, col, actual_all=None):
    """per-match metrics. df: candidate rows with pts (actual) and prediction col.
    actual_all: full actual rows per match (players who played) for top-11 truth; defaults to df rows that played."""
    rows = []
    act = actual_all if actual_all is not None else df[df.played == 1]
    act_g = {k: g for k, g in act.groupby('match_id')}
    for mid, g in df.groupby('match_id'):
        a = act_g.get(mid)
        if a is None or len(a) < 20:
            continue
        top11 = set(a.sort_values('pts', ascending=False).player_id.head(11))
        top1 = a.sort_values('pts', ascending=False).player_id.iloc[0]
        pick = g.loc[best_xi(g, col)]
        pred_top3 = list(g.sort_values(col, ascending=False).player_id.head(3))
        rho = spearmanr(g[col], g.pts).correlation if g[col].nunique() > 1 else np.nan
        rows.append(dict(match_id=mid, spearman=rho, p_at_11=len(top11 & set(pick.player_id)) / 11,
                         cap_hit3=float(top1 in pred_top3), cap_hit1=float(top1 == pred_top3[0]),
                         mae=float(np.mean(np.abs(g[col] - g.pts))),
                         xi_pts=float(pick.pts.sum()), best_pts=float(a.sort_values('pts', ascending=False).pts.head(11).sum())))
    return pd.DataFrame(rows)


def calib(p, y, bins=10):
    q = pd.cut(p, np.linspace(0, 1, bins + 1), include_lowest=True)
    t = pd.DataFrame({'p': p, 'y': y, 'b': q}).groupby('b', observed=True).agg(n=('y', 'size'), pred=('p', 'mean'), actual=('y', 'mean'))
    brier = float(np.mean((p - y) ** 2)); base = float(np.mean((y.mean() - y) ** 2))
    ece = float((t.n * (t.pred - t.actual).abs()).sum() / t.n.sum())
    return t.reset_index(), dict(brier=brier, brier_base=base, ece=ece)
