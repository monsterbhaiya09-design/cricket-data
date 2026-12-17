"""Fit the production models (v2.0) on all men's T20 rows since 2016 (no-result matches dropped) and save LightGBM text models.
usage: python train.py <models_dir> [group ...]   groups: post post_ord pre post_dist pre_dist  (needs {OUT}/feat_post|pre.parquet)
  <v>_reg_s<k>.txt : expected points, SEEDS seeds averaged at predict time (lean features, reports/final_model.md)
  <v>_clf.txt      : P(50+)
  <v>_lt15/_p30.txt: P(<15 pts) / P(30+ pts) classifiers -> banker score = P(30+) - P(<15)
  <v>_q90.txt      : 90th-percentile points (upside)
Same model/params as the walk-forward backtest (work/final/exp.py), so the backtest numbers describe these models.
"""
import sys, os, json, datetime as dt
import pandas as pd, lightgbm as lgb
from common import OUT, prep, feats, SEEDS
from model import PARAMS

MODELS = sys.argv[1] if len(sys.argv) > 1 else 'models'
WHICH = sys.argv[2:] or ['post', 'post_ord', 'pre', 'post_dist', 'pre_dist']
os.makedirs(MODELS, exist_ok=True)
meta_f = os.path.join(MODELS, 'meta.json')
meta = json.load(open(meta_f)) if os.path.exists(meta_f) else {}
data = {}


def rows(variant):
    v = 'pre' if variant == 'pre' else 'post'
    if v not in data:
        d = prep(pd.read_parquet(f'{OUT}/feat_{v}.parquet'))
        d = d[d.mdate >= '2016-01-01']
        if os.environ.get('TRAIN_UNTIL'):   # backtest/validation only
            d = d[d.mdate < os.environ['TRAIN_UNTIL']]
        if 'nr' in d:
            d = d[d.nr != 1]
        data[v] = d
    return data[v]


def save(name, m, d, f, extra=None):
    m.booster_.save_model(os.path.join(MODELS, f'{name}.txt'))
    meta[name] = dict(rows=int(len(d)), trained_until=str(d.mdate.max().date()), features=f,
                      fitted_at=dt.datetime.utcnow().strftime('%Y-%m-%dT%H:%MZ'), **(extra or {}))
    print(name, len(d), d.mdate.max().date(), flush=True)


for grp in WHICH:
    variant = grp.replace('_dist', '')
    d = rows(variant); f = feats(variant); X = d[f].astype(float); y = d.pts.astype(float)
    if not grp.endswith('_dist'):
        for s in range(SEEDS):
            save(f'{variant}_reg_s{s}', lgb.LGBMRegressor(**{**PARAMS, 'random_state': s}).fit(X, y), d, f, {'seed': s})
    else:
        save(f'{variant}_clf', lgb.LGBMClassifier(**PARAMS).fit(X, (y >= 50).astype(int)), d, f)
        save(f'{variant}_lt15', lgb.LGBMClassifier(**PARAMS).fit(X, (y < 15).astype(int)), d, f)
        save(f'{variant}_p30', lgb.LGBMClassifier(**PARAMS).fit(X, (y >= 30).astype(int)), d, f)
        save(f'{variant}_q90', lgb.LGBMRegressor(**{**PARAMS, 'objective': 'quantile', 'alpha': 0.9}).fit(X, y), d, f)
    # 'post_reg' key kept for the CI model-age check
    meta['post_reg'] = meta.get('post_reg_s0', meta.get('post_reg', {}))
    meta['version'] = '2.0'
    json.dump(meta, open(meta_f, 'w'), indent=1)
