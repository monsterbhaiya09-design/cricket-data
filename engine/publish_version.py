"""Gzip app.db and write version.json for in-app updates.

Usage: python engine/publish_version.py <app.db> <out_dir> [<previous version.json>] [--force]
Exit code 0 and prints PUBLISH=1 when data changed (or --force), PUBLISH=0 when identical to previous.
version = UTC yyyymmddHHMM integer; only bumps when the data content changes.
"""
import gzip, hashlib, json, os, shutil, sqlite3, sys, datetime

args = [a for a in sys.argv[1:] if not a.startswith('--')]
force = '--force' in sys.argv
db, out = args[0], args[1]
prev_path = args[2] if len(args) > 2 else None
os.makedirs(out, exist_ok=True)

con = sqlite3.connect(db)
meta = dict(con.execute('select k, v from meta').fetchall())
n_players = con.execute('select count(*) from players').fetchone()[0]
n_matches = con.execute('select count(*) from matches').fetchone()[0]
n_pvp = con.execute('select count(*) from pvp').fetchone()[0]
try:
    n_sc = con.execute('select count(*) from scorecard').fetchone()[0]
except Exception:
    n_sc = 0
con.close()
fingerprint = f"{meta.get('last_match')}|{n_matches}|{n_players}|{n_pvp}|{meta.get('schema')}" + (f"|sc{n_sc}" if n_sc else '')

prev = {}
if prev_path and os.path.exists(prev_path):
    try:
        prev = json.load(open(prev_path))
    except Exception:
        prev = {}

if prev.get('fingerprint') == fingerprint and not force:
    print('Data unchanged since version', prev.get('version'))
    print('PUBLISH=0')
    sys.exit(0)

gz = os.path.join(out, 'app.db.gz')
with open(db, 'rb') as f, gzip.open(gz, 'wb', compresslevel=9) as g:
    shutil.copyfileobj(f, g, 1 << 20)

def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()

v = {
    'version': int(datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d%H%M')),
    'schema': int(meta.get('schema', 1)),
    'latest_match': meta.get('last_match'),
    'matches': n_matches,
    'players': n_players,
    'built_at': meta.get('built_at'),
    'size': os.path.getsize(gz),
    'sha256': sha(gz),
    'db_size': os.path.getsize(db),
    'db_sha256': sha(db),
    'fingerprint': fingerprint,
    'sc_from': meta.get('sc_from'),
    'url': 'https://github.com/monsterbhaiya09-design/cricket-data/releases/download/data-latest/app.db.gz',
}
json.dump(v, open(os.path.join(out, 'version.json'), 'w'), indent=1)
print(json.dumps(v, indent=1))
print('PUBLISH=1')
