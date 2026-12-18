"""Frozen prediction archive + actual fantasy points (prediction vs actual).

pred_archive.json (state dir; published as release assets pred_archive.json.gz + predictions_history.json):
  schema 2, one entry per match id, kept 60 days by start time.
  kind  'live'     : the last prediction we PUBLISHED BEFORE THE SCHEDULED START. Rewritten by every predictions run
                     while now < start (a post-toss version is never replaced by a pre-toss one), never touched after it.
        'live_v1'  : migrated from the v1 predictions_history.json (Best XI + C/VC only; written up to 15 min after
                     start by the old code - the model still only used pre-match data).
        'backfill' : made AFTER the match by engine/predict/backfill.py with models trained only on matches before the
                     backfill window and features strictly before the match date ("Backfilled ... sirf pre-match data se").
  act   actual Dream11 points (per format) from Cricsheet once the match is published there (src 'cricsheet', final).
        live.json only carries team totals and any CricketData scorecard costs credits, so there is no provisional source.
No API calls here: everything comes from predictions.json output and the Cricsheet points tables (fp.parquet).
"""
import os, json, gzip, datetime as dt
import numpy as np, pandas as pd

SCHEMA = 2
ACT_V = 1          # bump to recompute stored actuals after a change in how they are computed
KEEP_DAYS = 60
FNAME = 'pred_archive.json'
LABELS = {'live': 'Live prediction (match se pehle publish hua)',
          'live_v1': 'Live prediction (match se pehle publish hua; sirf Best XI + C/VC archive hua)',
          'backfill': 'Backfilled (match ke baad banaya, sirf pre-match data se)'}
PKEYS = ('n', 't', 'r', 'x', 'p', 'p3', 'lo', 'u', 'bk', 'up', 'xi', 'c', 'pid')
CKEYS = ('p', 'c', 'v', 'l', 'x', 'h', 'f')


def _now():
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def _iso(t):
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def _ts(s):
    if not s:
        return None
    s = str(s).replace('Z', '')
    for f in ('%Y-%m-%dT%H:%M:%S', '%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
        try:
            return dt.datetime.strptime(s[:19] if 'T' in s or ' ' in s else s, f)
        except ValueError:
            continue
    return None


# ------------------------------------------------------------------ load / save
def load(state):
    p = os.path.join(state, FNAME)
    try:
        a = json.load(open(p))
        if a.get('schema') == SCHEMA:
            return a
    except Exception:
        pass
    a = {'schema': SCHEMA, 'matches': {}}
    # one-time migration of the v1 file (Best XI + C/VC of each match, kept since 17 Dec 2026)
    try:
        h = json.load(open(os.path.join(state, 'predictions_history.json')))
        for k, v in h.get('matches', {}).items():
            if not v.get('players'):
                continue
            ps = [dict(n=x.get('n'), t=x.get('t', 0), r=x.get('r') or 'BAT', x=x.get('x'), p=x.get('p'), xi=True, c=x.get('c'), pid=x.get('pid'))
                  for x in v['players']]
            a['matches'][k] = dict(id=k, start=v['start'] if str(v['start']).endswith('Z') else v['start'] + 'Z', name=v.get('name'),
                                   series=v.get('series'), teams=[dict(name=t, short='') for t in v.get('teams', [])], venue=v.get('venue'),
                                   lineup=v.get('lineup'), variant='post' if v.get('lineup') == 'confirmed' else 'pre', xi_pts=v.get('xi_pts'),
                                   kind='live_v1', snap=None, players=ps, combos=[], fg=None, gender=None, fmt=None)
        print(f'[archive] migrated {len(a["matches"])} v1 entries')
    except Exception:
        pass
    return a


def save(a, state, out_dir=None):
    """state/pred_archive.json (+ .gz for the app) and the v1-compatible predictions_history.json (app <= 2.0.1)."""
    t = _now()
    cut = t - dt.timedelta(days=KEEP_DAYS)
    a['matches'] = {k: v for k, v in a['matches'].items() if (_ts(v.get('start')) or t) >= cut}
    dedupe(a)
    a['track'] = track(a)
    a['updated'] = _iso(t)
    a['labels'] = LABELS
    s = json.dumps(a, separators=(',', ':'), ensure_ascii=False)
    for d in {state, out_dir or state}:
        open(os.path.join(d, FNAME), 'w').write(s)
        with gzip.open(os.path.join(d, FNAME + '.gz'), 'wb', compresslevel=9) as g:
            g.write(s.encode())
    v1 = {'schema': 1, 'updated': a['updated'], 'matches': {}}
    for k, v in a['matches'].items():
        if v['kind'] not in ('live', 'live_v1'):
            continue
        v1['matches'][k] = dict(id=k, start=v['start'], name=v.get('name'), series=v.get('series'), teams=[x['name'] for x in v['teams']],
                                venue=v.get('venue'), lineup=v.get('lineup'), xi_pts=v.get('xi_pts'),
                                players=[dict(n=x['n'], t=x['t'], pid=x.get('pid'), x=x.get('x'), p=x.get('p'), c=x.get('c'), r=x.get('r'))
                                         for x in v['players'] if x.get('xi')])
    for d in {state, out_dir or state}:
        json.dump(v1, open(os.path.join(d, 'predictions_history.json'), 'w'), separators=(',', ':'), ensure_ascii=False)
    return len(s)


def dedupe(a):
    """the same fixture under a hand-typed 'manual-' id and the CricketData id: keep the API one (or the newer snap)."""
    ms = a['matches']
    seen = {}
    for k, v in sorted(ms.items(), key=lambda kv: (kv[0].startswith('manual-'), kv[1].get('kind') == 'backfill')):
        st = _ts(v.get('start'))
        key = frozenset(x['name'] for x in v.get('teams', []))
        dup = next((k2 for k2, (key2, st2) in seen.items() if key2 == key and st and st2 and abs((st - st2).total_seconds()) < 4 * 3600), None)
        if dup is not None:
            if v.get('act') and not ms[dup].get('act'):
                ms[dup]['act'] = v['act']
            del ms[k]
            continue
        seen[k] = (key, st)


# ------------------------------------------------------------------ snapshots
def entry(m, kind, snap):
    """compact archive entry from one predictions.json match (drivers / context dropped)."""
    ps = [{k: p[k] for k in PKEYS if p.get(k) is not None} for p in m['players']]
    for p in ps:
        if not p.get('xi'):
            p.pop('xi', None)
    combos = [{k: c[k] for k in CKEYS if k in c} for c in (m.get('combos') or [])]
    keep = ('id', 'start', 'name', 'series', 'venue', 'venue_key', 'tier', 'fmt', 'fg', 'gender', 'src_fg', 'proxy', 'acc', 'event',
            'team_type', 'lineup', 'variant', 'toss', 'xi_pts', 'batting_order', 'model_used', 'tc')
    e = {k: m.get(k) for k in keep}
    e['teams'] = [dict(name=t['name'], short=t.get('short') or '', api=t.get('api')) for t in m['teams']]
    e.update(kind=kind, snap=_iso(snap), players=ps, combos=combos)
    return e


def snapshot(a, matches, now=None):
    """store every prediction of this run whose match has not reached its scheduled start yet."""
    now = now or _now()
    n_new = n_upd = 0
    for m in matches:
        st = _ts(m.get('start'))
        if st is None or now >= st:
            continue   # started (or unknown start): the archived pre-start version stays frozen
        old = a['matches'].get(m['id'])
        if old and old.get('kind') == 'live' and old.get('variant') == 'post' and m.get('variant') != 'post':
            continue   # never replace a post-toss (confirmed XI) prediction by a pre-toss one
        if old and old.get('kind') == 'backfill':
            continue
        a['matches'][m['id']] = entry(m, 'live', now)
        n_upd += bool(old); n_new += not old
    print(f'[archive] snapshots: {n_new} new, {n_upd} updated (pre-start), {len(a["matches"])} archived')


def merge_backfill(a, path):
    """add backfilled entries for matches with no live snapshot (never replaces a live one)."""
    try:
        bf = json.load(open(path))
    except Exception:
        return 0
    n = 0
    live_keys = [(frozenset(x['name'] for x in v['teams']), _ts(v['start'])) for v in a['matches'].values() if v['kind'] != 'backfill']
    for k, v in bf.get('matches', {}).items():
        if k in a['matches']:
            continue
        key, st = frozenset(x['name'] for x in v['teams']), _ts(v['start'])
        if any(key == k2 and st and s2 and abs((st.date() - s2.date()).days) <= 1 for k2, s2 in live_keys):
            continue
        a['matches'][k] = v; n += 1
    print(f'[archive] backfill entries added: {n}')
    return n


# ------------------------------------------------------------------ actuals
def fmt_key(v):
    fg = v.get('fg')
    if not fg:
        f = (v.get('fmt') or '').upper()
        fg = 'OD' if f in ('ODI', 'LISTA', 'ODM') else ('MD' if f in ('TEST', 'FC', 'MDM') else 'T20')
    g = v.get('gender') or ('female' if 'women' in (v.get('name') or '').lower() else 'male')
    return f'{fg}_{g}'


def _find_mid(v, ctx):
    """Cricsheet match for an archive entry: same two teams; Cricsheet's (local) date within the plausible offset of the UTC start."""
    if v.get('cs_mid'):
        return v['cs_mid']
    st = _ts(v.get('start'))
    if st is None or len(v.get('teams', [])) < 2:
        return None
    names = {v['teams'][0]['name'], v['teams'][1]['name']}
    c = ctx[(ctx.team1.isin(names)) & (ctx.team2.isin(names)) & (ctx.team1 != ctx.team2)]
    if not len(c):
        return None
    d0 = pd.Timestamp(st.date())
    allowed = [0]
    if st.hour >= 10:
        allowed.append(1)     # east of UTC: local date can be the next day
    if st.hour <= 11:
        allowed.append(-1)    # west of UTC (Americas): local date can be the previous day
    days = ((c.mdate - d0).dt.days)
    c = c[days.isin(allowed)]
    if not len(c):
        return None
    c = c.assign(_d=(c.mdate - d0).dt.days.abs()).sort_values('_d')
    return str(c.match_id.iloc[0])


def _role_from_match(r, fg):
    q = {'T20': 12, 'OD': 24, 'MD': 36}.get(fg, 12)
    if r.stumpings > 0:
        return 'WK'
    if r.balls_bowled >= q and r.order_listed <= 6:
        return 'AR'
    if r.balls_bowled >= q:
        return 'BOWL'
    return 'BAT'


def compute_actuals(a, groups, names=None, force=False):
    """groups: {fg: (fp, ctx)} Cricsheet points tables (fp.pts = Dream11 points of that format incl. +4 for playing)."""
    import combos as CB
    names = names or {}
    done = 0
    for k, v in a['matches'].items():
        act = v.get('act') or {}
        if act.get('src') == 'cricsheet' and act.get('v') == ACT_V and not force:
            continue
        key = fmt_key(v); fg, gender = key.split('_')
        if fg not in groups:
            continue
        fp, ctx = groups[fg]
        ctx = ctx[ctx.gender == gender]
        mid = _find_mid(v, ctx)
        if mid is None:
            continue
        cr = ctx[ctx.match_id.astype(str) == mid].iloc[0]
        g = fp[fp.match_id.astype(str) == mid]
        if len(g) < 18:
            continue
        tnames = [x['name'] for x in v['teams']]
        side = {tnames[0]: 0, tnames[1]: 1}
        if cr.result == 'no result':
            v['act'] = dict(src='cricsheet', v=ACT_V, mid=mid, nr=True); done += 1
            continue
        pts = {r.player_id: float(r.pts) for r in g.itertuples()}
        ps = v['players']
        pids = [p.get('pid') for p in ps]
        a_list = [None if (pid is None or pid not in pts) else round(pts[pid]) for pid in pids]
        # everyone who played: candidates' roles where we have them, else from the match itself
        crole = {p['pid']: p.get('r') for p in ps if p.get('pid')}
        allp = []
        for r in g.itertuples():
            allp.append(dict(pid=r.player_id, t=side.get(r.team, 0 if r.team == g.team.iloc[0] else 1), pts=float(r.pts),
                             r=crole.get(r.player_id) or _role_from_match(r, fg)))
        allp.sort(key=lambda x: -x['pts'])
        top = allp[:11]
        topset = {x['pid'] for x in top}
        cand_idx = {pid: i for i, pid in enumerate(pids) if pid}
        extra = []
        for x in allp:
            if x['pid'] not in cand_idx:
                extra.append([names.get(x['pid'], x['pid']), x['t'], round(x['pts']), x['r'], x['pid']])
        xi = [i for i, p in enumerate(ps) if p.get('xi')]
        hits = sum(1 for i in xi if pids[i] in topset)
        ci = next((i for i, p in enumerate(ps) if p.get('c') == 'C'), None)
        vi = next((i for i, p in enumerate(ps) if p.get('c') == 'VC'), None)
        pa = lambda i: 0.0 if i is None or a_list[i] is None else float(pts[pids[i]])
        xi_score = sum(pa(i) for i in xi) + pa(ci) + 0.5 * pa(vi) if len(xi) == 11 else None
        bk = sorted([(p['bk'], i) for i, p in enumerate(ps) if p.get('bk')])
        bks = [[i, a_list[i], bool(a_list[i] is not None and pts[pids[i]] >= 30)] for _, i in bk]
        combos = v.get('combos') or []
        csc, chits = [], []
        for c in combos:
            ok = len(c.get('p', [])) == 11 and all(0 <= j < len(ps) for j in c['p'])
            if not ok:
                csc.append(None); chits.append(None); continue
            csc.append(round(sum(pa(j) for j in c['p']) + pa(c['c']) + 0.5 * pa(c['v']), 1))
            chits.append(sum(1 for j in c['p'] if pids[j] in topset))
        roles = [x['r'] for x in allp]
        hk, hind = CB.hindsight_best(np.array([x['pts'] for x in allp]), roles, np.array([x['t'] for x in allp]))
        best = max([s for s in csc if s is not None], default=None)
        o = dict(src='cricsheet', v=ACT_V, mid=mid, a=a_list, extra=extra, hits=hits if len(xi) == 11 else None, n_xi=len(xi),
                 top=[[cand_idx.get(x['pid'], -1), round(x['pts'])] + ([names.get(x['pid'], x['pid']), x['t']] if x['pid'] not in cand_idx else [])
                      for x in top],
                 c=[ci, a_list[ci] if ci is not None else None], vc=[vi, a_list[vi] if vi is not None else None],
                 xi_score=round(xi_score, 1) if xi_score is not None else None, bk=bks,
                 combos=csc, combo_hits=chits, best20=best, best20_i=csc.index(best) if best is not None else None,
                 best20_hits=max([h for h in chits if h is not None], default=None),
                 hind=round(hind, 1) if hind == hind else None,
                 hind_names=[names.get(allp[j]['pid'], allp[j]['pid']) for j in hk[:2]] if hk else [],
                 share=round(best / hind, 3) if best is not None and hind and hind == hind else None,
                 xi_share=round(xi_score / hind, 3) if xi_score is not None and hind and hind == hind else None,
                 winner=cr.winner_c if isinstance(cr.winner_c, str) else None)
        if v.get('pre'):
            o['pre_hits'] = sum(1 for pid in v['pre'].get('xi', []) if pid in topset)
            o['pre_c'] = round(pts.get(v['pre'].get('c'), 0))
        v['act'] = o; done += 1
    print(f'[archive] actuals computed for {done} matches')
    return done


# ------------------------------------------------------------------ track record
def _stats(es):
    h = [e['act']['hits'] for e in es if e['act'].get('hits') is not None]
    if not h:
        return None
    c = [e['act']['c'][1] or 0 for e in es if e['act'].get('c') and e['act']['c'][0] is not None]
    bk = [b[2] for e in es for b in e['act'].get('bk', [])]
    sh = [e['act']['share'] for e in es if e['act'].get('share') is not None]
    bh = [e['act']['best20_hits'] for e in es if e['act'].get('best20_hits') is not None]
    return dict(n=len(h), hits=round(float(np.mean(h)), 2), se=round(float(np.std(h, ddof=1) / np.sqrt(len(h))), 2) if len(h) > 1 else None,
                c_pts=round(float(np.mean(c)), 1) if c else None, bk=round(float(np.mean(bk)), 3) if bk else None, bk_n=len(bk),
                share=round(float(np.mean(sh)), 3) if sh else None, best20_hits=round(float(np.mean(bh)), 2) if bh else None)


def track(a):
    es = [v for v in a['matches'].values() if v.get('act', {}).get('src') == 'cricsheet' and not v['act'].get('nr')]
    out = {'all': {}, 'by_fmt': {}}
    for kind in ('live', 'backfill'):
        ks = [e for e in es if (e['kind'] in ('live', 'live_v1')) == (kind == 'live')]
        out['all'][kind] = _stats(ks)
        for fk in sorted({fmt_key(e) for e in ks}):
            out['by_fmt'].setdefault(fk, {})[kind] = _stats([e for e in ks if fmt_key(e) == fk])
    out['all']['both'] = _stats(es)
    return out
