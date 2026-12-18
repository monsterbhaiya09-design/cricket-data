"""Daily post-mortem (no API calls): what our archived predictions got right / wrong once Cricsheet results are in.

learn(archive) -> summary dict (also embedded in pred_archive.json track.learn for the app's "Kya seekha" card)
write(state, summary, md_path): appends today's entry to STATE/learning_log.json and rewrites reports/daily_learning.md.
All numbers are measured on matches in the archive (live + backfilled), split by snapshot (pre / post lineup);
a pattern is only called out when it has enough rows, and small samples are labelled as such.
"""
import os, json, datetime as dt
import numpy as np
from archive import fmt_key, _iso, _now

MIN_N = 20          # rows before a pattern is called out
FMT_L = {'T20_male': "Men's T20", 'T20_female': "Women's T20", 'OD_male': "Men's ODI/List-A", 'OD_female': "Women's ODI/List-A",
         'MD_male': "Men's Test/FC", 'MD_female': "Women's Test"}
ROLE_L = {'WK': 'keepers', 'BAT': 'batters', 'AR': 'all-rounders', 'BOWL': 'bowlers'}


def _rows(a):
    """one row per (match, snapshot, candidate player) with actual points known"""
    rows, ms = [], []
    for e in a['matches'].values():
        if not (e.get('act') or {}).get('src') == 'cricsheet' or e['act'].get('nr'):
            continue
        for var, sn in e['v'].items():
            act = sn.get('act') or {}
            if act.get('hits') is None:
                continue
            top = {t[0] for t in act.get('top', []) if t[0] >= 0}
            ms.append(dict(id=e['id'], kind='backfill' if e['kind'] == 'backfill' else 'live', var=var, fmt=fmt_key(e),
                           tt=e.get('team_type') or '?', venue=(e.get('venue_key') or '').split('|')[0], hits=act['hits'],
                           missed=act.get('missed', []), c=(act.get('c') or [None, None])[1], top3c=None,
                           share=act.get('share'), xi_share=act.get('xi_share')))
            for i, p in enumerate(sn['players']):
                av = act['a'][i] if i < len(act.get('a', [])) else None
                rows.append(dict(var=var, fmt=fmt_key(e), r=p.get('r') or '?', x=p.get('x') or 0, a=av, dnp=av is None,
                                 xi=bool(p.get('xi')), top=i in top, tt=e.get('team_type') or '?'))
    return rows, ms


def learn(a):
    rows, ms = _rows(a)
    out = dict(updated=_iso(_now()), matches=len({m['id'] for m in ms}), snapshots=len(ms), bullets=[], tables={})
    if not ms:
        out['bullets'].append('Abhi tak koi scored match nahi - Cricsheet scorecard aane ke baad seekhna shuru hoga.')
        return out
    T = out['tables']
    # hits by snapshot / format / team type / kind
    def agg(key):
        g = {}
        for m in ms:
            g.setdefault(key(m), []).append(m['hits'])
        return {k: dict(n=len(v), hits=round(float(np.mean(v)), 2), se=round(float(np.std(v, ddof=1) / np.sqrt(len(v))), 2) if len(v) > 1 else None)
                for k, v in sorted(g.items())}
    T['by_var'] = agg(lambda m: m['var'])
    T['by_fmt_var'] = agg(lambda m: f"{m['fmt']}|{m['var']}")
    T['by_team_type'] = agg(lambda m: f"{m['tt']}|{m['var']}")
    T['by_kind'] = agg(lambda m: f"{m['kind']}|{m['var']}")
    ven = agg(lambda m: m['venue'] or '?')
    T['venues'] = {k: v for k, v in ven.items() if v['n'] >= 3}
    # role: bias (actual - expected) of players who played, XI pick precision, top-11 recall
    T['roles'] = {}
    for r in ('WK', 'BAT', 'AR', 'BOWL'):
        pl = [x for x in rows if x['r'] == r and not x['dnp'] and x['var'] == 'post']   # post: expected pts not mixed with chance of not playing
        xi = [x for x in rows if x['r'] == r and x['xi']]
        tp = [x for x in rows if x['r'] == r and x['top']]
        if not pl and not xi:
            continue
        mx = float(np.mean([x['x'] for x in pl])) if pl else 0
        T['roles'][r] = dict(n=len(pl), bias=round(float(np.mean([x['a'] - x['x'] for x in pl])), 1) if pl else 0.0,
                             bias_pct=round((float(np.mean([x['a'] for x in pl])) - mx) / mx, 3) if pl and mx > 0 else None,
                             xi_n=len(xi), xi_in_top=round(sum(x['top'] for x in xi) / len(xi), 3) if xi else None,
                             top_n=len(tp), top_caught=round(sum(x['xi'] for x in tp) / len(tp), 3) if tp else None)
    # pre-lineup picks who did not play
    pre_xi = [x for x in rows if x['var'] == 'pre' and x['xi']]
    T['pre_xi_dnp'] = dict(n=len(pre_xi), rate=round(sum(x['dnp'] for x in pre_xi) / len(pre_xi), 3) if pre_xi else None)
    # why hindsight-best players were missed
    mr = [m2 for m in ms for m2 in m['missed']]
    if mr:
        npool = sum(1 for x in mr if x[3] == 'not_in_pool')
        near = sum(1 for x in mr if x[3] == 'ranked' and x[4] is not None and x[4] <= 15)
        T['missed'] = dict(n=len(mr), not_in_pool=round(npool / len(mr), 3), ranked_12_15=round(near / len(mr), 3),
                           ranked_16plus=round((len(mr) - npool - near) / len(mr), 3))
    # bullets ("Kya seekha"), only where the sample allows
    B = out['bullets']
    bv = T['by_var']
    if 'pre' in bv and 'post' in bv:
        B.append(f"Lineup ke baad Best XI {bv['post']['hits']}/11 ({bv['post']['n']} matches) vs lineup se pehle {bv['pre']['hits']}/11 "
                 f"({bv['pre']['n']}) - playing XI pata hone se fark padta hai" + ('' if min(bv['pre']['n'], bv['post']['n']) >= MIN_N else ' (sample chhota hai)') + '.')
    elif bv:
        k, v = next(iter(bv.items()))
        B.append(f"{'Lineup ke baad' if k == 'post' else 'Lineup se pehle'}: Best XI average {v['hits']}/11 over {v['n']} matches"
                 + ('' if v['n'] >= MIN_N else ' (sample chhota hai)') + '.')
    d = T['pre_xi_dnp']
    if d['rate'] is not None and d['n'] >= MIN_N and d['rate'] >= 0.08:
        B.append(f"Lineup se pehle ki picks mein {d['rate'] * 100:.0f}% players khele hi nahi ({d['n']} picks) - squad/XI news sabse bada sudhaar hai.")
    rl = [(r, v) for r, v in T['roles'].items() if v['n'] >= MIN_N or v.get('top_n', 0) >= MIN_N]
    if rl:
        rb = [(r, v) for r, v in rl if v.get('bias_pct') is not None]
        if rb:
            r, v = max(rb, key=lambda kv: abs(kv[1]['bias_pct']))
            if abs(v['bias_pct']) >= 0.10:
                B.append(f"{ROLE_L[r].capitalize()} ko hum {'kam' if v['bias_pct'] > 0 else 'zyada'} aank rahe the: actual points expected se "
                         f"{abs(v['bias_pct']) * 100:.0f}% {'zyada' if v['bias_pct'] > 0 else 'kam'} (lineup ke baad, {v['n']} player-matches).")
        rc = [(r, v) for r, v in rl if v['top_caught'] is not None and v['top_n'] >= MIN_N]
        if rc:
            r, v = min(rc, key=lambda kv: kv[1]['top_caught'])
            B.append(f"Top-11 scorers mein se {ROLE_L[r]} sabse kam pakde: {v['top_caught'] * 100:.0f}% ({v['top_n']}).")
    if 'missed' in T and T['missed']['n'] >= MIN_N:
        x = T['missed']
        B.append(f"Best possible team ke jo players hum chooke: {x['not_in_pool'] * 100:.0f}% hamare pool mein the hi nahi, "
                 f"{x['ranked_12_15'] * 100:.0f}% 12-15th rank par the (kareeb), {x['ranked_16plus'] * 100:.0f}% neeche.")
    fv = [(k, v) for k, v in T['by_fmt_var'].items() if v['n'] >= 5]
    if len(fv) >= 2:
        hi = max(fv, key=lambda kv: kv[1]['hits']); lo = min(fv, key=lambda kv: kv[1]['hits'])
        if hi[0] != lo[0]:
            lab = lambda k: f"{FMT_L.get(k.split('|')[0], k.split('|')[0])} ({'baad' if k.endswith('post') else 'pehle'})"
            B.append(f"Sabse achha: {lab(hi[0])} {hi[1]['hits']}/11 ({hi[1]['n']}); sabse kamzor: {lab(lo[0])} {lo[1]['hits']}/11 ({lo[1]['n']}).")
    B.append('Yeh sab measured hai (archive ke matches par); chhote samples mein 1/11 ka fark normal noise hai.')
    return out


def write(state, summary, md_path=None, gate=None):
    p = os.path.join(state, 'learning_log.json')
    try:
        log = json.load(open(p))
    except Exception:
        log = {'schema': 1, 'days': {}}
    day = _now().strftime('%Y-%m-%d')
    log['days'][day] = dict(matches=summary['matches'], snapshots=summary['snapshots'], by_var=summary['tables'].get('by_var'),
                            bullets=summary['bullets'], **({'model_gate': gate} if gate else {}))
    log['days'] = dict(sorted(log['days'].items())[-120:])
    log['latest'] = summary
    if gate:
        log['last_gate'] = gate
    json.dump(log, open(p, 'w'), indent=1, ensure_ascii=False)
    if md_path:
        os.makedirs(os.path.dirname(md_path), exist_ok=True)
        T = summary['tables']
        L = [f"# Daily learning ({day})", '', f"Scored matches in the archive (last 60 days): {summary['matches']} "
             f"({summary['snapshots']} snapshots). Live = published before the start; backfill = made afterwards from pre-match data only.", '',
             '## Kya seekha', ''] + [f'- {b}' for b in summary['bullets']] + ['', '## Best XI hits/11 by snapshot', '', '| group | n | hits/11 | se |', '|---|---|---|---|']
        for k in ('by_kind', 'by_fmt_var', 'by_team_type'):
            for g, v in T.get(k, {}).items():
                L.append(f"| {g} | {v['n']} | {v['hits']} | {v['se'] if v['se'] is not None else '-'} |")
        L += ['', '## Roles (players who played)', '', '| role | n (post) | actual - expected | our XI picks in top 11 | top-11 scorers we picked |', '|---|---|---|---|---|']
        for r, v in T.get('roles', {}).items():
            L.append(f"| {r} | {v['n']} | {v['bias']:+.1f} ({(v['bias_pct'] or 0) * 100:+.0f}%) | {v['xi_in_top']} | {v['top_caught']} |")
        if 'missed' in T:
            x = T['missed']
            L += ['', f"## Missed hindsight-best players (n={x['n']})", '', f"not in our pool {x['not_in_pool']}, ranked 12-15 {x['ranked_12_15']}, ranked 16+ {x['ranked_16plus']}"]
        if T.get('venues'):
            L += ['', '## Venues (3+ scored matches)', '', '| venue | n | hits/11 |', '|---|---|---|'] + \
                 [f"| {k} | {v['n']} | {v['hits']} |" for k, v in sorted(T['venues'].items(), key=lambda kv: kv[1]['hits'])]
        g = gate or log.get('last_gate')
        if g:
            L += ['', '## Weekly model check (champion vs challenger)', '', '```', json.dumps(g, indent=1), '```']
        open(md_path, 'w').write('\n'.join(L) + '\n')
    return log
