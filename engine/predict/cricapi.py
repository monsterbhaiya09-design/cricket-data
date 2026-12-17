"""CricketData.org (api.cricapi.com) client with a disk cache and a hard daily credit budget.

- Key comes from env CRICKETDATA_API_KEY (GitHub secret of the same name). No key -> every call returns None
  (the pipeline then degrades: no new fixtures; cached fixtures/squads keep being used).
- The key is never printed, logged or cached: the 'apikey' field CricketData echoes back is stripped.
- Free plan: 100 credits/day; "fantasy" endpoints (squads, scorecard, points) cost 10 credits per hit.
  Budget split (2026-12-17): predictions may spend BUDGET (CRICAPI_BUDGET, default 60) credits/day of their own;
  live scores (engine/live_scores.py) have 35. Both also stop when the server's `info.hitsToday` for the key
  reaches TOTAL_CAP (default 95), so the two jobs together stay under the free 100/day.
"""
import os, json, time, re, datetime as dt, urllib.request, urllib.parse, urllib.error

BASE = 'https://api.cricapi.com/v1/'
FANTASY = {'match_squad', 'series_squad', 'match_scorecard', 'match_points', 'match_bbb'}
COST = lambda ep: 10 if ep in FANTASY else 1


def _today():
    return dt.datetime.utcnow().strftime('%Y-%m-%d')


class CricAPI:
    def __init__(self, state_dir, budget=None, dry=False):
        self.key = os.environ.get('CRICKETDATA_API_KEY', '').strip()
        self.dir = os.path.join(state_dir, 'api_cache'); os.makedirs(self.dir, exist_ok=True)
        self.usage_f = os.path.join(state_dir, 'usage.json')
        self.budget = int(budget or os.environ.get('CRICAPI_BUDGET', 60))
        self.total_cap = int(os.environ.get('TOTAL_CAP', 95))
        self.dry = dry
        self.usage = self._load_usage()
        self.calls = []   # this run: (endpoint, cost, ok)

    # ---------- usage ----------
    def _load_usage(self):
        try:
            u = json.load(open(self.usage_f))
        except Exception:
            u = {}
        if u.get('date') != _today():
            hist = u.get('history', {})
            if u.get('date'):
                hist[u['date']] = {'hits': u.get('hits', 0), 'by_endpoint': u.get('by_endpoint', {})}
            hist = dict(sorted(hist.items())[-30:])
            u = {'date': _today(), 'hits': 0, 'server_hits': None, 'limit': 100, 'by_endpoint': {}, 'history': hist}
        return u

    def save(self):
        json.dump(self.usage, open(self.usage_f, 'w'), indent=1)

    def hits_today(self):
        """credits this job spent today (its own counter)"""
        return self.usage.get('hits', 0)

    def key_hits_today(self):
        s = self.usage.get('server_hits')
        return max(self.usage.get('hits', 0), s if s is not None else 0)

    def can_spend(self, ep):
        return self.hits_today() + COST(ep) <= self.budget and self.key_hits_today() + COST(ep) <= self.total_cap

    @property
    def enabled(self):
        return bool(self.key) and not self.dry

    # ---------- cache ----------
    def _cpath(self, ep, params):
        tag = '_'.join(f'{k}-{v}' for k, v in sorted(params.items()))
        tag = re.sub(r'[^A-Za-z0-9_.-]+', '_', tag)[:120]
        return os.path.join(self.dir, f'{ep}__{tag}.json')

    def cached(self, ep, params, max_age_h=None):
        p = self._cpath(ep, params)
        if not os.path.exists(p):
            return None
        d = json.load(open(p))
        if max_age_h is not None and time.time() - d.get('_fetched', 0) > max_age_h * 3600:
            return None
        return d

    def get(self, ep, max_age_h=None, **params):
        """cached-or-fetch. Returns the JSON dict (status/data/info) or None. max_age_h=None -> always fetch."""
        if max_age_h is not None:
            c = self.cached(ep, params, max_age_h)
            if c is not None:
                return c
        if not self.enabled:
            return None
        allow = os.environ.get('CRICAPI_ALLOW')
        if allow and ep not in allow.split(','):
            return None
        if not self.can_spend(ep):
            print(f'[cricapi] budget: skip {ep} {params} (hits today {self.hits_today()}, budget {self.budget})')
            return None
        q = urllib.parse.urlencode(params)
        url = f'{BASE}{ep}?apikey={self.key}' + (f'&{q}' if q else '')
        d, ok = None, False
        for attempt in range(2):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'cricket-data-pipeline'}), timeout=30) as r:
                    d = json.loads(r.read().decode('utf-8'))
                break
            except Exception as e:  # never print e with url (contains key)
                print(f'[cricapi] {ep} {params}: {type(e).__name__}')
                time.sleep(3)
        self.usage['hits'] = self.usage.get('hits', 0) + COST(ep)
        self.usage['by_endpoint'][ep] = self.usage['by_endpoint'].get(ep, 0) + COST(ep)
        if isinstance(d, dict):
            d.pop('apikey', None)
            info = d.get('info') or {}
            if isinstance(info.get('hitsToday'), (int, float)):
                self.usage['server_hits'] = int(info['hitsToday'])
            if isinstance(info.get('hitsLimit'), (int, float)):
                self.usage['limit'] = int(info['hitsLimit'])
                self.total_cap = min(self.total_cap, int(info['hitsLimit']) - 5)
            ok = d.get('status') == 'success'
            if not ok:
                print(f"[cricapi] {ep} {params}: status={d.get('status')} reason={str(d.get('reason') or d.get('message') or '')[:160]}")
            d['_fetched'] = time.time()
            if ok:
                json.dump(d, open(self._cpath(ep, params), 'w'))
        self.calls.append((ep, COST(ep), ok))
        self.save()
        return d if ok else (d if isinstance(d, dict) else None)
