"""Gzip the scorecard archive (matches older than app.db's scorecard window) for on-demand download in the app.

Usage: python engine/publish_scorecards.py <scorecards_old.db> <out_dir> [<previous scorecards_old.json>]
Prints PUBLISH_SC=1 when the archive content changed (it changes about once a quarter), else PUBLISH_SC=0.
Writes out_dir/scorecards_old.db.gz + scorecards_old.json {version, sc_to, n, size, sha256, db_size, db_sha256, fingerprint, url}.
"""
import gzip, hashlib, json, os, shutil, sqlite3, sys, datetime

db, out = sys.argv[1], sys.argv[2]
prev_p = sys.argv[3] if len(sys.argv) > 3 else None
os.makedirs(out, exist_ok=True)
con = sqlite3.connect(db)
meta = dict(con.execute('select k, v from meta').fetchall())
h = hashlib.sha256()
for mid, z in con.execute('select mid, z from scorecard_z order by mid'):
    h.update(mid.encode()); h.update(z)
con.close()
fp = f"{meta.get('sc_to')}|{meta.get('n')}|{h.hexdigest()[:16]}"
prev = {}
try:
    prev = json.load(open(prev_p)) if prev_p else {}
except Exception:
    pass
if prev.get('fingerprint') == fp:
    print('scorecard archive unchanged'); print('PUBLISH_SC=0'); sys.exit(0)

def sha(p):
    x = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            x.update(b)
    return x.hexdigest()

gz = os.path.join(out, 'scorecards_old.db.gz')
with open(db, 'rb') as f, gzip.open(gz, 'wb', compresslevel=9) as g:
    shutil.copyfileobj(f, g, 1 << 20)
v = {'version': int(datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d%H%M')), 'sc_to': meta.get('sc_to'),
     'n': int(meta.get('n') or 0), 'size': os.path.getsize(gz), 'sha256': sha(gz), 'db_size': os.path.getsize(db),
     'db_sha256': sha(db), 'fingerprint': fp,
     'url': 'https://github.com/monsterbhaiya09-design/cricket-data/releases/download/data-latest/scorecards_old.db.gz'}
json.dump(v, open(os.path.join(out, 'scorecards_old.json'), 'w'), indent=1)
print(json.dumps(v, indent=1)); print('PUBLISH_SC=1')
