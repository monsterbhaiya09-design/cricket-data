#!/usr/bin/env bash
# Weekly COMBINED challenger (engine/predict/combined.py; reports/combined_v1). No CricketData API calls; production untouched.
# usage: bash engine/predict/ci_challenger.sh <champion_models_root>
#   called by ci_predict.sh daily (after predictions are written) and by .github/workflows/challenger.yml (manual).
# Release data-latest assets (only this script writes them):
#   challenger_cmb.tar.gz : combined models, production layout (men's T20 at the root, other groups in <FG>_<gender>/), post_reg_s0..4 only
#   combined_gate.json    : forward ledger (one row per unseen decided match: champion vs combined hits/11 + XI pts) + pooled decision
# Each week (challenger >= 7 days old, or FORCE_CMB=1): 1) score the current combined challenger vs the champion on decided matches
# dated after both models' trained_until (model_gate.py --combined), 2) retrain the combined challenger on all data.
# promote_ready (pooled n>=150, hits diff > 2 SE, XI pts not worse) is only a flag: nothing here changes models.tar.gz/predictions.json.
set -uo pipefail
CH=${1:?champion models root}
ROOT=$PWD
export PREDICT_DIR_T20=${PREDICT_DIR_T20:-${PREDICT_DIR:-/tmp/predict}} PREDICT_DIR_OD=${PREDICT_DIR_OD:-/tmp/predict_OD} PREDICT_DIR_MD=${PREDICT_DIR_MD:-/tmp/predict_MD}
CMB=/tmp/cmb_models; CDL=/tmp/cmb_dl; LEDGER=$CDL/combined_gate.json
mkdir -p $CMB $CDL
gh release download data-latest -p challenger_cmb.tar.gz -D $CDL --clobber 2>/dev/null && tar xzf $CDL/challenger_cmb.tar.gz -C $CMB || echo "no combined challenger yet"
gh release download data-latest -p combined_gate.json -D $CDL --clobber 2>/dev/null || echo "no combined ledger yet"
age() { python -c "import json,datetime as d;m=json.load(open('$1/meta.json'));t=d.datetime.strptime(m['post_reg']['fitted_at'],'%Y-%m-%dT%H:%MZ');print((d.datetime.utcnow()-t).days)" 2>/dev/null || echo 99; }
A=$(age $CMB); echo "combined challenger age ${A} d (99 = none)"
if [ "$A" -lt 7 ] && [ "${FORCE_CMB:-0}" != "1" ]; then echo "combined challenger is fresh - nothing to do"; exit 0; fi
if [ -f $CMB/meta.json ]; then
  echo "== combined gate: champion vs combined challenger on matches neither has seen"
  ( cd engine/predict && python model_gate.py --champion $CH --combined $CMB --ledger $LEDGER ) || echo "combined gate failed (ledger unchanged)"
  [ -f $LEDGER ] && gh release upload data-latest $LEDGER --clobber
fi
echo "== retraining the combined challenger"
NEW=/tmp/cmb_new; rm -rf $NEW; mkdir -p $NEW
for G in "T20 male" "T20 female" "OD male" "OD female" "MD male"; do
  set -- $G; K=${1}_${2}
  case $1 in T20) D=$PREDICT_DIR_T20;; OD) D=$PREDICT_DIR_OD;; MD) D=$PREDICT_DIR_MD;; esac
  if [ "$K" = "T20_male" ]; then FO=$D; DEST=$NEW; else FO=/tmp/feat/$K; DEST=$NEW/$K; fi
  ( cd engine/predict; export PFMT=$1 GENDER=$2 PREDICT_DIR=$D FEAT_OUT=$FO; mkdir -p $FO $DEST
    if [ ! -f $FO/feat_post.parquet ]; then   # built earlier in this run only when the champion was retrained
      python features.py base && for r in "2014 2019" "2020 2023" "2024 2099"; do python features.py mu post $r || exit 1; done && python features.py join post || exit 1
    fi
    python train_combined.py $DEST ) || { echo "combined training $K failed (group skipped)"; rm -rf $DEST/*.txt; }
done
if ls $NEW/*.txt >/dev/null 2>&1; then
  tar czf $CDL/challenger_cmb.tar.gz -C $NEW . && gh release upload data-latest $CDL/challenger_cmb.tar.gz --clobber && echo "challenger_cmb.tar.gz uploaded ($(stat -c %s $CDL/challenger_cmb.tar.gz) bytes)"
else
  echo "men's T20 combined training failed - previous challenger kept"
fi
