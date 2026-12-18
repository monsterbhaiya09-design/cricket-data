"""Cheap pre-check for the match-day refresh workflow (stdlib only, no API calls).
usage: python refresh_needed.py STATE_DIR  -> prints needed=1|0 and why"""
import sys, json, os, datetime as dt
from fixtures import is_not_t20, toss_worth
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
            and toss_worth(f) \
            and not (f.get('toss') and (f.get('post_toss_squad_done') or learn.get('post_toss_squad_useful') is False)):
        why.append(f"toss/XI window: {f['name']}")
    if not f.get('squads') and not f.get('match_started') and f.get('has_squad') and t0 - now <= dt.timedelta(hours=40):
        tr = f.get('squad_tried')
        if not tr or now - P(tr) >= dt.timedelta(hours=6):
            why.append(f"squad pending: {f['name']}")
# live.json (what the app shows) lists a fixture in the window that we neither track nor explain -> free light discovery
if len(sys.argv) > 2 and os.path.exists(sys.argv[2]):
    try:
        L = json.load(open(sys.argv[2])); sk = json.load(open(os.path.join(st, 'skipped.json'))) if os.path.exists(os.path.join(st, 'skipped.json')) else {}
        for m in L.get('upcoming', []):
            t0 = P(m['start'])
            if now <= t0 <= now + dt.timedelta(days=4) and m['id'] not in fx and m['id'] not in sk:
                why.append(f"new in live.json: {m.get('name') or m['id']}"); break
    except Exception as e:
        print('live.json check failed:', type(e).__name__, file=sys.stderr)
print('needed=' + ('1' if why else '0'))
for w in why:
    print('  -', w, file=sys.stderr)
