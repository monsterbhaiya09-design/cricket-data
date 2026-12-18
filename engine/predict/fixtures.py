"""Upcoming men's T20 fixtures, squads and toss/playing-XI from CricketData.org, with a persistent state.

State (STATE_DIR, persisted between GitHub Actions runs as release asset predict_state.tar.gz):
  fixtures.json   tracked matches {api_match_id: {...}} incl. squads, toss, XI
  learn.json      what we learned about the API (series_squad allowed? does match_squad after toss = XI?)
  api_cache/      raw responses (apikey stripped)
Only T20I (both teams known as international sides in our data) and the major leagues in features.MAJOR
(IPL, BBL, PSL, CPL, SA20, ILT20, MLC, BPL, LPL, Blast, Super Smash) are kept.
"""
import os, re, json, datetime as dt
from difflib import SequenceMatcher

UTC = dt.timezone.utc
LEAGUES = [  # (regex on series name, Cricsheet event, tier)
    (r'indian premier league|\bipl\b', 'Indian Premier League', 'IPL'),
    (r"big bash league|\bbbl\b", 'Big Bash League', 'major'),
    (r'pakistan super league|\bpsl\b', 'Pakistan Super League', 'major'),
    (r'caribbean premier league|\bcpl\b', 'Caribbean Premier League', 'major'),
    (r'\bsa20\b', 'SA20', 'major'),
    (r'international league t20|\bilt20\b', 'International League T20', 'major'),
    (r'major league cricket', 'Major League Cricket', 'major'),
    (r'bangladesh premier league|\bbpl\b', 'Bangladesh Premier League', 'major'),
    (r'lanka premier league|\blpl\b', 'Lanka Premier League', 'major'),
    (r'vitality blast|t20 blast', 'Vitality Blast Men', 'major'),
    (r'super smash', 'Super Smash', 'major'),
]
WATCH_SEARCH = ['Indian Premier League', 'Big Bash League', 'Pakistan Super League', 'Caribbean Premier League', 'SA20',
                'International League T20', 'Major League Cricket', 'Bangladesh Premier League', 'Lanka Premier League',
                'Super Smash', 'Vitality Blast']
EXCLUDE = re.compile(r'women|\bu-?19\b|under[- ]19|softball|legends|masters|\bu-?23\b|emerging|\bxi\b|unofficial|\ba\b team', re.I)
NOT_T20 = re.compile(r'\bODI\b|one[- ]day|world cup qualifier|50[- ]over|\btest\b', re.I)
TEAM_ALIAS = {'united states': 'United States of America', 'usa': 'United States of America', 'uae': 'United Arab Emirates',
              'royal challengers bangalore': 'Royal Challengers Bengaluru', 'kings xi punjab': 'Punjab Kings',
              'delhi daredevils': 'Delhi Capitals', 'png': 'Papua New Guinea'}


def now_utc():
    return dt.datetime.now(UTC)


def parse_gmt(s):
    try:
        return dt.datetime.fromisoformat(s.replace('Z', '')).replace(tzinfo=UTC)
    except Exception:
        return None


def is_not_t20(f):
    return bool(NOT_T20.search(f.get('series', '') + ' ' + f.get('name', ''))) and not re.search(r'T20', f.get('series', ''), re.I)


def norm(s):
    return re.sub(r'[^a-z0-9]+', ' ', (s or '').lower()).strip()


def classify(series_name):
    n = series_name or ''
    for rx, ev, tier in LEAGUES:
        if re.search(rx, n, re.I):
            return ev, tier
    return None, None


class Known:
    """teams/venues present in our (Cricsheet) data, men's T20 only."""
    def __init__(self, ctx):
        c = ctx[ctx.gender == 'male']
        recent = c[c.mdate >= c.mdate.max() - dt.timedelta(days=4 * 365)]
        self.intl = set(recent[recent.team_type == 'international'][['team1_c', 'team2_c']].stack())
        self.club = {}
        for ev, g in recent[recent.team_type != 'international'].groupby('event'):
            self.club[ev] = set(g[['team1_c', 'team2_c']].stack())
        v = c.groupby('venue_key').size()
        self.venues = v.to_dict()

    def team(self, api_name, event=None):
        pool = self.intl if event is None else self.club.get(event, set())
        a = TEAM_ALIAS.get(norm(api_name), api_name)
        for t in pool:
            if norm(t) == norm(a):
                return t
        best = max(pool, key=lambda t: SequenceMatcher(None, norm(t), norm(a)).ratio(), default=None)
        if best and SequenceMatcher(None, norm(best), norm(a)).ratio() >= 0.86:
            return best
        return None

    def venue(self, api_venue):
        if not api_venue:
            return None
        parts = [p.strip() for p in api_venue.split(',')]
        name, city = parts[0], (parts[-1] if len(parts) > 1 else '')
        k = norm(name) + '|' + norm(city)
        if k in self.venues:
            return k
        cands = [(SequenceMatcher(None, norm(name), v.split('|')[0]).ratio() + (0.15 if city and norm(city) == v.split('|')[-1] else 0), -self.venues[v], v)
                 for v in self.venues]
        s, _, v = max(cands)
        return v if s >= 0.95 else None


def _load(p, default):
    try:
        return json.load(open(p))
    except Exception:
        return default


class Fixtures:
    def __init__(self, state_dir, api, known, days=3):
        self.dir, self.api, self.known, self.days = state_dir, api, known, days
        self.f = os.path.join(state_dir, 'fixtures.json')
        self.lf = os.path.join(state_dir, 'learn.json')
        self.fx = _load(self.f, {})
        self.learn = _load(self.lf, {})
        self.log = []

    def save(self):
        json.dump(self.fx, open(self.f, 'w'), indent=1, default=str)
        json.dump(self.learn, open(self.lf, 'w'), indent=1)

    # ------------------------------------------------------------ discovery
    def _candidate_series(self):
        ids = {}
        self._current = []
        # 1) series that have a match around now (currentMatches, all pages)
        off, total = 0, 1
        while off < total and off < 200:
            d = self.api.get('currentMatches', max_age_h=3, offset=off)
            if not d or d.get('status') != 'success':
                break
            total = (d.get('info') or {}).get('totalRows', 0) or 0
            for m in d.get('data') or []:
                if m.get('matchType') == 't20' and m.get('series_id') and not EXCLUDE.search(m.get('name', '')):
                    ids[m['series_id']] = m.get('name', '').split(',')[-1].strip()
                    self._current.append(m)
            off += 25
        # 2) watch-listed leagues (weekly search) - catches a league that starts in the next days
        today = now_utc().date()
        for term in WATCH_SEARCH:
            d = self.api.get('series', max_age_h=24 * 7, offset=0, search=term)
            for s in (d or {}).get('data') or []:
                name = s.get('name', '')
                if EXCLUDE.search(name) or not (s.get('t20') or 0):
                    continue
                yrs = [int(y) for y in re.findall(r'20\d\d', name)]
                if not yrs or max(yrs) < today.year - 1 or min(yrs) > today.year + 1:
                    continue
                sd = parse_gmt(s.get('startDate', '') + 'T00:00:00') if re.match(r'\d{4}-\d\d-\d\d', s.get('startDate', '')) else None
                if sd and not (today - dt.timedelta(days=80) <= sd.date() <= today + dt.timedelta(days=self.days)):
                    continue
                ids.setdefault(s['id'], name)
        return ids

    def discover(self):
        """refresh the list of tracked fixtures (series_info per candidate series, cached ~20 h)."""
        if not self.api.enabled:
            self.log.append('no API key: fixture discovery skipped (using cached fixtures only)')
            return
        now = now_utc()
        series = self._candidate_series()
        added = 0
        lists = []
        for sid, sname in series.items():
            d = self.api.get('series_info', max_age_h=20, offset=0, id=sid)
            if not d or d.get('status') != 'success':
                continue
            info = (d.get('data') or {}).get('info') or {}
            lists.append((sid, info.get('name') or sname, (d.get('data') or {}).get('matchList') or []))
        seen = {m.get('id') for _, _, ml in lists for m in ml}
        # matches from currentMatches whose series_info we could not read (saves hits / survives errors)
        for m in self._current:
            if m.get('id') not in seen:
                lists.append((m.get('series_id'), m.get('name', '').split(',')[-1].strip(), [m]))
        for sid, sname, ml in lists:
            if EXCLUDE.search(sname) or NOT_T20.search(sname) and not re.search(r'T20', sname, re.I):
                continue   # CricketData tags 50-over qualifiers 't20': trust the series name
            ev, tier = classify(sname)
            for m in ml:
                if m.get('matchType') != 't20' or EXCLUDE.search(m.get('name', '')):
                    continue
                t0 = parse_gmt(m.get('dateTimeGMT', ''))
                if not t0 or not (now - dt.timedelta(hours=5) <= t0 <= now + dt.timedelta(days=self.days)):
                    continue
                teams = m.get('teams') or []
                if len(teams) != 2 or any(norm(t) in ('tbc', 'tba', 'tbd') or 'winner' in norm(t) or 'loser' in norm(t) for t in teams):
                    continue
                rec = self._mk(m, sname, sid, ev, tier)
                if rec is None:
                    continue
                old = self.fx.get(m['id'], {})
                for k in ('squads', 'toss', 'xi', 'squad_src', 'xi_src', 'status_checks', 'squad_tried', 'post_toss_squad_done'):
                    if k in old:
                        rec[k] = old[k]
                if m['id'] not in self.fx:
                    added += 1
                rec['has_squad'] = rec['has_squad'] or bool(old.get('has_squad'))   # cached series_info may be older than match_info
                self.fx[m['id']] = {**old, **rec}
        for k in [k for k, f in self.fx.items() if is_not_t20(f)]:
            self.fx.pop(k)
        self.log.append(f'discovery: {len(series)} candidate series, {added} new fixtures, {len(self.fx)} tracked')

    def _mk(self, m, sname, sid, ev, tier):
        teams = m['teams']
        if ev:   # league
            ct = [self.known.team(t, ev) for t in teams]
            fmt, team_type, event = 'T20', 'club', ev
        else:    # T20I only when both are international sides in our data
            ct = [self.known.team(t) for t in teams]
            if not all(ct) and not re.search(r't20i', sname + ' ' + m.get('name', ''), re.I):
                return None
            fmt, team_type, event = 'T20I', 'international', re.sub(r',?\s*20\d\d(-\d\d)?$', '', sname).strip()
            full = {'India', 'Australia', 'England', 'South Africa', 'New Zealand', 'Pakistan', 'Sri Lanka', 'West Indies',
                    'Bangladesh', 'Afghanistan', 'Zimbabwe', 'Ireland'}
            tier = 'T20I_full' if all(c in full for c in ct) else 'T20I_assoc'
        if not all(ct):
            return None
        return dict(id=m['id'], name=m.get('name'), series=sname, series_id=sid, start=m.get('dateTimeGMT'),
                    venue_raw=m.get('venue'), venue_key=self.known.venue(m.get('venue')), api_teams=teams, teams=ct,
                    fmt=fmt, team_type=team_type, event=event, tier=tier, match_started=bool(m.get('matchStarted')),
                    match_ended=bool(m.get('matchEnded')), has_squad=bool(m.get('hasSquad')),
                    team_img={ti.get('name'): ti.get('img') for ti in m.get('teamInfo') or []},
                    team_short={ti.get('name'): ti.get('shortname') for ti in m.get('teamInfo') or []})

    def add_manual(self, path):
        """fixtures typed in by hand (manual_fixtures.json: [{series, teams:[a,b], start (UTC ISO), venue}]) - used when the
        API key is missing or a league is not in the API; dropped when the API lists the same match."""
        try:
            rows = json.load(open(path))
        except Exception:
            return
        now = now_utc(); n = 0
        api = [f for f in self.fx.values() if not f.get('manual')]
        for r in rows:
            t0 = parse_gmt(r.get('start', ''))
            if not t0 or not (now - dt.timedelta(hours=5) <= t0 <= now + dt.timedelta(days=self.days)):
                continue
            ev, tier = classify(r.get('series', ''))
            mid = 'manual-' + t0.strftime('%Y%m%d%H%M') + '-' + norm(r['teams'][0]).replace(' ', '')[:12] + '-' + norm(r['teams'][1]).replace(' ', '')[:12]
            dup = any(sorted(f['teams']) == sorted(self.known.team(t, ev) or t for t in r['teams'])
                      and abs((parse_gmt(f['start']) - t0).total_seconds()) < 12 * 3600 for f in api)
            if dup:
                self.fx.pop(mid, None); continue
            m = dict(id=mid, name=r.get('name') or f"{r['teams'][0]} vs {r['teams'][1]}, {r.get('series', '')}", matchType='t20',
                     dateTimeGMT=t0.strftime('%Y-%m-%dT%H:%M:%S'), venue=r.get('venue'), teams=r['teams'], teamInfo=[])
            rec = self._mk(m, r.get('series', ''), None, ev, tier)
            if rec is None:
                continue
            rec['manual'] = True
            old = self.fx.get(mid, {})
            self.fx[mid] = {**old, **rec}; n += 1
        if n:
            self.log.append(f'manual fixtures: {n} in window')

    def prune(self):
        now = now_utc()
        for k in list(self.fx):
            t0 = parse_gmt(self.fx[k].get('start', ''))
            if t0 is None or t0 < now - dt.timedelta(hours=10):
                del self.fx[k]

    def upcoming(self):
        now = now_utc()
        out = [f for f in self.fx.values() if parse_gmt(f['start']) and parse_gmt(f['start']) >= now - dt.timedelta(hours=5)
               and not f.get('match_ended') and not is_not_t20(f)]
        return sorted(out, key=lambda f: f['start'])

    # ------------------------------------------------------------ squads
    @staticmethod
    def _players(team_obj):
        out = []
        for p in team_obj.get('players') or []:
            if not p.get('name'):
                continue
            flags = {k: v for k, v in p.items() if re.search(r'play|xi|sub|bench|impact', k, re.I)}
            out.append(dict(api_id=p.get('id'), name=p['name'], role=p.get('role'), bat=p.get('battingStyle'),
                            bowl=p.get('bowlingStyle'), country=p.get('country'), img=p.get('playerImg'), flags=flags))
        return out

    def _assign(self, f, team_lists, src):
        """team_lists: list of (api team name, players). -> f['squads'] {canonical team: players}"""
        sq = {}
        for tname, pl in team_lists:
            for api_t, ct in zip(f['api_teams'], f['teams']):
                if norm(tname) == norm(api_t) or SequenceMatcher(None, norm(tname), norm(api_t)).ratio() >= 0.85 \
                        or (f['team_short'].get(api_t) and norm(tname) == norm(f['team_short'][api_t])):
                    sq[ct] = pl
        if len(sq) == 2:
            f['squads'], f['squad_src'] = sq, src
            return True
        return False

    def fetch_squads(self, reserve=24):
        """one squad per match (series_squad covers every match of a series when the plan allows it)."""
        prio = {'IPL': 0, 'T20I_full': 1, 'major': 2, 'T20I_assoc': 3}
        todo = [f for f in self.upcoming() if not f.get('squads') and not f.get('match_started') and not f.get('manual')]
        todo.sort(key=lambda f: (prio.get(f['tier'], 9), f['start']))
        done_series = {}
        for f in todo:
            if not self.api.enabled:
                break
            tried = parse_gmt(f.get('squad_tried', '')) if f.get('squad_tried') else None
            if tried and now_utc() - tried < dt.timedelta(hours=6):
                continue   # not announced at the last try: retry at most every 6 h
            if not f.get('has_squad'):
                self.log.append(f"squads: {f['name']}: API reports no squad yet (hasSquad false) - no credits spent, recent-XI pool")
                continue   # match_squad returns data:[] for 10 credits when hasSquad is false (seen 18 Dec: 5 x 10 credits wasted)
            t0 = parse_gmt(f['start'])
            if t0 - now_utc() > dt.timedelta(hours=40):
                continue   # squads are usually announced late; don't spend credits days ahead
            if self.api.hits_today() + 10 > self.api.budget - reserve:
                self.log.append(f"squads: budget reserve reached, {f['name']} uses recent-XI pool")
                continue
            ok = False
            if self.learn.get('series_squad', True) is not False:
                d = done_series.get(f['series_id']) or self.api.get('series_squad', max_age_h=48, id=f['series_id'])
                done_series[f['series_id']] = d
                if d and d.get('status') == 'success' and d.get('data'):
                    self.learn['series_squad'] = True
                    ok = self._assign(f, [(t.get('teamName', ''), self._players(t)) for t in d['data']], 'series_squad')
                elif d is not None:
                    self.learn['series_squad'] = False
                    self.learn['series_squad_reason'] = str(d.get('reason') or d.get('status'))[:200]
            if not ok:
                d = self.api.get('match_squad', max_age_h=48, id=f['id'])
                if d and d.get('status') == 'success' and d.get('data'):
                    ok = self._assign(f, [(t.get('teamName', ''), self._players(t)) for t in d['data']], 'match_squad')
                    self._schema('match_squad', d)
            f['squad_tried'] = now_utc().strftime('%Y-%m-%dT%H:%M:%S')
            self.log.append(f"squads: {f['name']} -> {f.get('squad_src') if ok else 'not available'}")

    def _schema(self, ep, d):
        try:
            data = d.get('data')
            if isinstance(data, list) and data and isinstance(data[0], dict):
                pk = sorted({k for t in data for p in (t.get('players') or []) for k in p})
                self.learn.setdefault('schema', {})[ep] = {'team_keys': sorted(data[0].keys()), 'player_keys': pk}
            elif isinstance(data, dict):
                self.learn.setdefault('schema', {})[ep] = {'keys': sorted(data.keys())}
        except Exception:
            pass

    # ------------------------------------------------------------ toss + XI (match-day refresh)
    def toss_window(self, f, now=None):
        now = now or now_utc()
        t0 = parse_gmt(f['start'])
        return t0 - dt.timedelta(minutes=75) <= now <= t0 + dt.timedelta(minutes=40)

    def update_toss(self):
        n = 0
        for f in self.upcoming():
            if f.get('manual') or f.get('xi') or not self.toss_window(f) or not self.api.enabled:
                continue
            if f.get('status_checks', 0) >= 5:
                continue
            if f.get('toss') and (f.get('post_toss_squad_done') or self.learn.get('post_toss_squad_useful') is False):
                continue   # toss known and no XI source left to try
            d = self.api.get('match_info', max_age_h=None, offset=0, id=f['id'])
            f['status_checks'] = f.get('status_checks', 0) + 1
            n += 1
            if not d or d.get('status') != 'success':
                continue
            m = d.get('data') or {}
            self._schema('match_info', d)
            f['match_started'] = bool(m.get('matchStarted')); f['match_ended'] = bool(m.get('matchEnded'))
            if 'hasSquad' in m:
                f['has_squad'] = bool(m.get('hasSquad'))
            tw = m.get('tossWinner')
            if tw:
                ct = next((c for a, c in zip(f['api_teams'], f['teams']) if norm(a) == norm(tw) or SequenceMatcher(None, norm(a), norm(tw)).ratio() > 0.85), None)
                f['toss'] = dict(winner=ct, winner_raw=tw, choice=(m.get('tossChoice') or '').lower())
            # playing XI inside match_info (if the API ever exposes it)
            xi = self._xi_from_obj(m, f)
            if xi:
                f['xi'], f['xi_src'] = xi, 'match_info'
            elif f.get('toss') and not f.get('post_toss_squad_done') and (self.learn.get('post_toss_squad_useful') is True or (
                    self.learn.get('post_toss_squad_useful') is None and self.learn.get('post_toss_squad_tries', 0) < 3)):
                f['post_toss_squad_done'] = True
                if f.get('has_squad') and self.api.hits_today() + 10 <= self.api.budget:
                    d2 = self.api.get('match_squad', max_age_h=None, id=f['id'])
                    if d2 and d2.get('status') == 'success' and d2.get('data'):
                        self._schema('match_squad', d2)
                        lists = [(t.get('teamName', ''), self._players(t)) for t in d2['data']]
                        xi = self._xi_from_lists(lists, f)
                        tries = self.learn.get('post_toss_squad_tries', 0) + 1
                        self.learn['post_toss_squad_tries'] = tries
                        if xi:
                            f['xi'], f['xi_src'] = xi, 'match_squad_post_toss'
                            self.learn['post_toss_squad_useful'] = True
                        elif tries >= 3 and not self.learn.get('post_toss_squad_useful'):
                            self.learn['post_toss_squad_useful'] = False
            self.log.append(f"toss check {f['name']}: toss={f.get('toss')}, xi={'yes' if f.get('xi') else 'no'}")
        return n

    def _xi_from_lists(self, lists, f):
        tmp = dict(f); tmp['team_short'] = f.get('team_short', {})
        xi = {}
        for tname, pl in lists:
            flagged = [p for p in pl if any(str(v).lower() in ('true', '1', 'yes', 'playing') for k, v in p['flags'].items()
                                            if not re.search(r'sub|bench', k, re.I))]
            chosen = flagged if 11 <= len(flagged) <= 12 else (pl if 11 <= len(pl) <= 12 else None)
            if chosen:
                for api_t, ct in zip(f['api_teams'], f['teams']):
                    if norm(tname) == norm(api_t) or SequenceMatcher(None, norm(tname), norm(api_t)).ratio() >= 0.85:
                        xi[ct] = [p['name'] for p in chosen]
        return xi if len(xi) == 2 else None

    def _xi_from_obj(self, m, f):
        for k, v in m.items():
            if re.search(r'playing|xi|lineup', k, re.I) and isinstance(v, list) and len(v) == 2 and all(isinstance(t, dict) for t in v):
                lists = [(t.get('teamName') or t.get('name') or '', self._players(t)) for t in v]
                return self._xi_from_lists(lists, f)
        return None
