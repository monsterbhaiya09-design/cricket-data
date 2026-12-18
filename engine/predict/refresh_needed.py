"""Cheap pre-check for the match-day refresh workflow (stdlib only, no API calls).
usage: python refresh_needed.py STATE_DIR  -> prints needed=1|0 and why"""
import sys, json, os, datetime as dt
from fixtures import is_not_t20
UTC = dt.timezone.utc
st = sys.argv[1]
now = dt.datetime.now(UTC)
P = lambda s: dt.datetime.fromisoformat(s.replace('Z', '')).replace(tzinfo=UTC)
try:
    fx = json.load(open(os.path.join(st, 'fixtures.json')))
except Exception:
    fx = {}
try:
    last = json.load(open(os.path.join(st, 'last_run.json')))
except Exception:
    last = {}
try:
    learn = json.load(open(os.path.join(st, 'learn.json')))
except Exception:
    learn = {}
why = []
if not last.get('discovered') or now - P(last['discovered']) > dt.timedelta(hours=20):
    why.append('fixture list older than 20 h')
for f in fx.values():
    t0 = P(f['start'])
    if f.get('manual') or f.get('match_ended') or t0 < now - dt.timedelta(hours=1) or is_not_t20(f):
        continue
    if t0 - dt.timedelta(minutes=75) <= now <= t0 + dt.timedelta(minutes=40) and not f.get('xi') and f.get('status_checks', 0) < 5 \
            and not (f.get('toss') and (f.get('post_toss_squad_done') or learn.get('post_toss_squad_useful') is False)):
        why.append(f"toss/XI window: {f['name']}")
    if not f.get('squads') and not f.get('match_started') and f.get('has_squad') and t0 - now <= dt.timedelta(hours=40):
        tr = f.get('squad_tried')
        if not tr or now - P(tr) >= dt.timedelta(hours=6):
            why.append(f"squad pending: {f['name']}")
print('needed=' + ('1' if why else '0'))
for w in why:
    print('  -', w, file=sys.stderr)
