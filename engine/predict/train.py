"""Fit the production models on all men's T20 rows since 2016 and save LightGBM text models.
usage: python train.py <models_dir> [post_reg|post_clf|pre_reg|pre_clf ...]   (needs {OUT}/feat_post|pre.parquet)
Same model/params as the walk-forward backtest (model.py), so the backtest numbers describe this model.
"""
import sys, os, json, datetime as dt
import pandas as pd
from common import OUT, prep, feats
from model import fit, PARAMS

MODELS = sys.argv[1] if len(sys.argv) > 1 else 'models'
WHICH = sys.argv[2:] or ['post_reg', 'post_clf', 'pre_reg', 'pre_clf']
os.makedirs(MODELS, exist_ok=True)
meta_f = os.path.join(MODELS, 'meta.json')
meta = json.load(open(meta_f)) if os.path.exists(meta_f) else {}
data = {}
for w in WHICH:
    variant, kind = w.split('_')
    if variant not in data:
        d = prep(pd.read_parquet(f'{OUT}/feat_{variant}.parquet'))
        data[variant] = d[d.mdate >= '2016-01-01']
    d = data[variant]
    m = fit(d, variant, kind=kind)
    m.booster_.save_model(os.path.join(MODELS, f'{w}.txt'))
    meta[w] = dict(rows=int(len(d)), trained_until=str(d.mdate.max().date()), features=m.feat_,
                   fitted_at=dt.datetime.utcnow().strftime('%Y-%m-%dT%H:%MZ'), params={k: v for k, v in PARAMS.items() if k != 'n_jobs'})
    print(w, len(d), d.mdate.max().date(), flush=True)
json.dump(meta, open(meta_f, 'w'), indent=1)
