#!/usr/bin/env bash
# Predictions in GitHub Actions (public repo cricket-data). usage: engine/predict/ci_predict.sh daily|refresh
#   daily  : after the daily data build (needs data/db/cricket.duckdb): points -> (weekly) retrain -> fixtures/squads -> predictions
#   refresh: match-day refresh: downloads predict_inputs + models + state from release data-latest, toss/XI check, re-predict
# Release data-latest assets written: predictions.json (app reads this), predict_state.tar.gz, predict_inputs.tar.gz, models.tar.gz
# Secret CRICKETDATA_API_KEY is optional: without it no API calls are made and the job still publishes (possibly empty) predictions.
set -euo pipefail
MODE=${1:-daily}
ROOT=$PWD
export PREDICT_DIR=/tmp/predict DUCK_TMP=/tmp/duck DUCK_MEM=${DUCK_MEM:-6GB}
export CRICKET_DB=$ROOT/data/db/cricket.duckdb
ST=$ROOT/pstate; MD=$ROOT/models; PO=$ROOT/pout; DL=/tmp/pdl
mkdir -p $PREDICT_DIR $DUCK_TMP $ST $MD $PO $DL
pip install -q lightgbm pandas numpy scikit-learn scipy rapidfuzz duckdb pyarrow

if gh release download data-latest -p predict_state.tar.gz -D $DL --clobber 2>/dev/null; then tar xzf $DL/predict_state.tar.gz -C $ST; else echo "no previous predict_state"; fi
[ -n "${CRICKETDATA_API_KEY:-}" ] && echo "CricketData API key: present" || echo "CricketData API key: MISSING (add repo secret CRICKETDATA_API_KEY) - no fixtures/squads will be fetched"

if [ "$MODE" = "daily" ]; then
  export STYLES=$ROOT/data/static/player_styles.parquet
  mkdir -p data/raw
  [ -s data/raw/people.csv ] || curl -fsSL --retry 3 -o data/raw/people.csv https://cricsheet.org/register/people.csv
  curl -fsSL --retry 3 -o data/raw/names.csv https://cricsheet.org/register/names.csv || echo "names.csv download failed (aliases skipped)"
  python engine/predict/points.py
  RETRAIN=${FORCE_RETRAIN:-0}
  if gh release download data-latest -p models.tar.gz -D $DL --clobber 2>/dev/null; then
    tar xzf $DL/models.tar.gz -C $MD
    AGE=$(python -c "import json,datetime as d;m=json.load(open('$MD/meta.json'));t=d.datetime.strptime(m['post_reg']['fitted_at'],'%Y-%m-%dT%H:%MZ');print((d.datetime.utcnow()-t).days)" 2>/dev/null || echo 99)
    MV=$(python -c "import json;print(json.load(open('$MD/meta.json')).get('version',''))" 2>/dev/null || echo "")
    echo "model age: $AGE days, version: ${MV:-old}"; [ "$AGE" -ge 7 ] && RETRAIN=1; [ "$MV" != "2.0" ] && RETRAIN=1
  else RETRAIN=1; fi
  if [ "$RETRAIN" = "1" ]; then
    echo "== retraining models (weekly)"
    ( cd engine/predict
      python features.py base
      for r in "2014 2020" "2021 2023" "2024 2099"; do python features.py mu post $r; done
      for r in "2014 2018" "2019 2021" "2022 2024" "2025 2099"; do python features.py mu pre $r; done
      python features.py join post; python features.py join pre
      rm -f $MD/*.txt $MD/meta.json
      python train.py $MD )
    tar czf $DL/models.tar.gz -C $MD .
  fi
  DV=$(python -c "import json;print(json.load(open('data/out/version.json'))['version'])" 2>/dev/null || python -c "import json;print(json.load(open('data/prev/version.json'))['version'])" 2>/dev/null || echo "")
  python engine/predict/predict_job.py --mode daily --state $ST --models $MD --out $PO --people data/raw/people.csv --names data/raw/names.csv --data-version "$DV" | tee /tmp/pjob.log
  # inputs for the light refresh job (no need to rebuild the database there)
  mkdir -p /tmp/pin && cp $PREDICT_DIR/fp.parquet $PREDICT_DIR/ctx.parquet $PREDICT_DIR/dl.parquet $STYLES data/raw/people.csv /tmp/pin/
  [ -s data/raw/names.csv ] && cp data/raw/names.csv /tmp/pin/ || true
  echo "$DV" > /tmp/pin/data_version.txt
  tar czf $DL/predict_inputs.tar.gz -C /tmp/pin .
else
  gh release download data-latest -p predict_inputs.tar.gz -D $DL --clobber
  gh release download data-latest -p models.tar.gz -D $DL --clobber
  mkdir -p /tmp/pin && tar xzf $DL/predict_inputs.tar.gz -C /tmp/pin && tar xzf $DL/models.tar.gz -C $MD
  cp /tmp/pin/fp.parquet /tmp/pin/ctx.parquet /tmp/pin/dl.parquet $PREDICT_DIR/
  export STYLES=/tmp/pin/player_styles.parquet
  python engine/predict/predict_job.py --mode refresh --state $ST --models $MD --out $PO --people /tmp/pin/people.csv \
    --names /tmp/pin/names.csv --data-version "$(cat /tmp/pin/data_version.txt 2>/dev/null)" | tee /tmp/pjob.log
fi

# never publish anything that contains the API key
if [ -n "${CRICKETDATA_API_KEY:-}" ] && grep -rqF "$CRICKETDATA_API_KEY" $ST $PO; then echo "API key found in output - aborting upload"; exit 1; fi
tar czf $DL/predict_state.tar.gz -C $ST .
if [ "$MODE" = "daily" ]; then
  gh release upload data-latest $DL/predict_inputs.tar.gz --clobber
  [ -f $MD/meta.json ] && { tar czf $DL/models.tar.gz -C $MD .; gh release upload data-latest $DL/models.tar.gz --clobber; }
fi
gh release upload data-latest $DL/predict_state.tar.gz --clobber
if grep -q 'CHANGED=1' /tmp/pjob.log; then
  gh release upload data-latest $PO/predictions.json --clobber
  [ -f $ST/predictions_history.json ] && gh release upload data-latest $ST/predictions_history.json --clobber || true
  echo "predictions.json published ($(stat -c %s $PO/predictions.json) bytes)"
fi
python - <<'PY'
import json
try:
    l = json.load(open('pstate/last_run.json')); u = json.load(open('pstate/usage.json'))
    print('SUMMARY', json.dumps({'matches': l.get('matches'), 'name_match': l.get('name_match'), 'hits_today': l.get('api_hits_today'),
                                'by_endpoint': u.get('by_endpoint')}))
except Exception as e:
    print('no summary', e)
PY
