"""Train the COMBINED challenger (combined.py; reports/combined_v1 config FIELD+ELO+PHASE+TIPS+TIER+C4) for one format group x gender.
Challenger only - production never loads these models (they live in their own folder / release asset challenger_cmb.tar.gz).
usage: python train_combined.py <dest_dir>
  env as train.py/features.py: PFMT, GENDER, FEAT_OUT (or PREDICT_DIR) with feat_post.parquet, STYLES,
  PREDICT_DIR_T20 / PREDICT_DIR_OD / PREDICT_DIR_MD (all three points tables, for the venue tiers pooled across formats).
Rows/params = production post model (mdate >= 2016, no-result matches dropped, model.PARAMS, SEEDS seeds) on LEAN 62 + 32 extra.
Writes post_reg_s<k>.txt + meta.json (version combined_v1). No pre-lineup / distribution heads: the gate compares confirmed-XI picks.
"""
import sys, os, json, datetime as dt
import pandas as pd, lightgbm as lgb
from common import OUT, prep, SEEDS
from model import PARAMS
import features as F
import combined as CB

dest = sys.argv[1]
os.makedirs(dest, exist_ok=True)
d = prep(pd.read_parquet(f'{OUT}/feat_post.parquet')).drop_duplicates(['match_id', 'player_id'])
d = d[d.mdate >= '2016-01-01']
if os.environ.get('TRAIN_UNTIL'):   # backtest/validation only
    d = d[d.mdate < os.environ['TRAIN_UNTIL']]
if 'nr' in d:
    d = d[d.nr != 1]
d = d.reset_index(drop=True)
S = CB.build(F.PFMT, F.GENDER)
d = CB.attach(d, S)
f = CB.feats()
X = d[f].astype(float); y = d.pts.astype(float)
for p in os.listdir(dest):
    if p.endswith('.txt') or p == 'meta.json':
        os.remove(os.path.join(dest, p))
meta = dict(version=CB.VERSION, config=CB.CONFIG, group=f'{F.PFMT}_{F.GENDER}', n_features=len(f),
            extra_coverage={c: round(float(d[c].notna().mean()), 3) for c in CB.EXTRA})
for s in range(SEEDS):
    m = lgb.LGBMRegressor(**{**PARAMS, 'random_state': s}).fit(X, y)
    name = f'post_reg_s{s}'
    m.booster_.save_model(os.path.join(dest, f'{name}.txt'))
    meta[name] = dict(rows=int(len(d)), trained_until=str(d.mdate.max().date()), features=f,
                      fitted_at=dt.datetime.utcnow().strftime('%Y-%m-%dT%H:%MZ'), seed=s)
    print(F.PFMT, F.GENDER, name, len(d), d.mdate.max().date(), flush=True)
meta['post_reg'] = meta['post_reg_s0']
json.dump(meta, open(os.path.join(dest, 'meta.json'), 'w'), indent=1)
