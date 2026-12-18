"""Merge pred_backfill.json + recompute actual points in STATE/pred_archive.json without predicting anything (no API calls).
usage: python archive_update.py STATE_DIR OUT_DIR    (env PREDICT_DIR*, STYLES, PEOPLE_CSV as for predict_job.py)"""
import os, sys
import pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from predict_job import update_archive

if __name__ == '__main__':
    st, out = sys.argv[1], sys.argv[2]
    os.makedirs(out, exist_ok=True)
    sty = pd.read_parquet(os.environ['STYLES']) if os.environ.get('STYLES') else None
    update_archive(st, out, [], sty)
