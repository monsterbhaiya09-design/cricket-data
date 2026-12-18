"""Diverse Dream11 team combinations by Monte-Carlo simulation (v2.0).

Each player's points are drawn from the empirical distribution of actual points of walk-forward rows with a similar
prediction (dist_table.json: 20 predicted-mean bins x bowls), linked by a small Gaussian-copula match factor (measured
within-team normal-score correlation +0.014, cross-team -0.010). For every simulated match the best legal team is a
candidate (with that simulation's top-2 as C/VC); candidates are scored on a second, independent set of simulations
(mean, 90th percentile = upside, 25th = floor) and N teams are picked with a cap on shared players:
Safe = highest mean, Upside = highest 90th percentile, Balanced = both. Order interleaves the labels so the first 5 and
first 10 are themselves balanced sets.
Dream11 rules: 11 players, max 7 from one side, WK 1-4, BAT 3-6, AR 1-4, BOWL 3-6 (credits not modelled: no data).
"""
import json, os, numpy as np
from scipy.stats import norm

ROLES = ['WK', 'BAT', 'AR', 'BOWL']
RMIN = np.array([1, 3, 1, 3]); RMAX = np.array([4, 6, 4, 6])
_T = {}
DIST_KEY = 'T20_male'   # format group x gender; dist/<key>.json (men's T20 = dist_table.json)


def table(key=None):
    key = key or DIST_KEY
    if key not in _T:
        here = os.path.dirname(os.path.abspath(__file__))
        p = os.path.join(here, 'dist', key + '.json')
        t = json.load(open(p if os.path.exists(p) else os.path.join(here, 'dist_table.json')))
        t['edges'] = np.array(t['edges']); t['pre_edges'] = np.array(t.get('pre_edges', t['edges'])); _T[key] = t
    return _T[key]


def quantile_rows(pred, bowls, variant='post'):
    """pre-toss uses its own table (built from pre-toss walk-forward rows, incl. 0 for players who were not picked)"""
    t = table(); pre = variant == 'pre' and 'pre_q' in t
    q = t['pre_q'] if pre else t['q']; b = np.searchsorted(t['pre_edges'] if pre else t['edges'], pred, side='right')
    return np.array([q.get(f'{bi}_{int(w)}') or q[f'{bi}_{1 - int(w)}'] for bi, w in zip(b, bowls)])  # (n, 41)


def simulate(pred, bowls, side, n_sims, rng, variant='post'):
    """(n_sims, n_players) simulated points. shift: optional per-player mean shift (pre-toss: none)."""
    t = table(); Q = quantile_rows(pred, bowls, variant); grid = np.linspace(0, 1, Q.shape[1])
    lam = np.sqrt(max(t.get('rho_team', 0.0), 0.0))
    m = rng.standard_normal((n_sims, 1)); e = rng.standard_normal((n_sims, len(pred)))
    sgn = np.where(np.asarray(side) == 0, 1.0, -1.0)[None, :]
    u = norm.cdf(lam * m * sgn + np.sqrt(1 - lam ** 2) * e)
    out = np.empty_like(u)
    for j in range(len(pred)):
        out[:, j] = np.interp(u[:, j], grid, Q[j])
    return out


def feasible_mins(role_idx, side):
    have = np.bincount(role_idx, minlength=4)
    return np.minimum(RMIN, have)


def best_legal(score, role_idx, side, rmin=None, max_side=7):
    """greedy best legal XI for one score vector; returns list of player indices (len 11) or None"""
    rmin = RMIN if rmin is None else rmin
    order = np.argsort(-score); cnt = np.zeros(4, int); sc = [0, 0]; pick = []
    for j in order:
        r = role_idx[j]; s = side[j]
        if cnt[r] >= RMAX[r] or sc[s] >= max_side:
            continue
        cnt[r] += 1
        need = np.maximum(rmin - cnt, 0).sum()
        if 11 - (len(pick) + 1) < need:
            cnt[r] -= 1; continue
        pick.append(j); sc[s] += 1
        if len(pick) == 11:
            return pick
    if len(pick) == 11:
        return pick
    if rmin.sum() > 0:
        # greedy can fail when the only player of a needed role (e.g. the one keeper) sits on a side that is already
        # full: seed the needed roles first (best of each), then fill greedily (seen 18 Dec: XIs without a keeper)
        pick, cnt, sc = [], np.zeros(4, int), [0, 0]
        for r in range(4):
            for j in [k for k in order if role_idx[k] == r][:rmin[r]]:
                pick.append(j); cnt[r] += 1; sc[side[j]] += 1
        if max(sc) <= max_side:
            for j in order:
                if len(pick) == 11:
                    break
                if j in pick or cnt[role_idx[j]] >= RMAX[role_idx[j]] or sc[side[j]] >= max_side:
                    continue
                pick.append(j); cnt[role_idx[j]] += 1; sc[side[j]] += 1
            if len(pick) == 11:
                return pick
    if rmin.sum() > 0:   # role mix impossible with this pool (unknown roles): relax the minimums
        return best_legal(score, role_idx, side, np.zeros(4, int), max_side)
    return None


def team_points(member, cap, vc, sims):
    """member: (K, n) 0/1; cap/vc: (K,) indices; sims: (S, n) -> (K, S) Dream11 totals (C x2, VC x1.5)"""
    base = member @ sims.T
    return base + sims[:, cap].T + 0.5 * sims[:, vc].T


def build(pred, bowls, roles, side, n_teams=20, n_sims=300, seed=0, max_overlap=8, variant='post', dist_key=None):
    """pred: expected pts; roles: 'WK'|'BAT'|'AR'|'BOWL'; side: 0/1. Returns list of dicts
    {p: [player idx...], c, vc, label, exp, p90, p25} ordered Safe/Balanced/Upside interleaved."""
    global DIST_KEY
    DIST_KEY = dist_key or 'T20_male'
    pred = np.asarray(pred, float); n = len(pred)
    role_idx = np.array([ROLES.index(r) if r in ROLES else 1 for r in roles]); side = np.asarray(side, int)
    rmin = feasible_mins(role_idx, side)
    rng = np.random.default_rng(seed)
    gen = simulate(pred, bowls, side, n_sims, rng, variant); ev = simulate(pred, bowls, side, n_sims, rng, variant)
    cands = {}
    for s in range(-1, n_sims):
        sc = pred if s < 0 else gen[s]
        pk = best_legal(sc, role_idx, side, rmin)
        if pk is None:
            continue
        pk = sorted(pk, key=lambda j: -sc[j])
        for c, v in ((pk[0], pk[1]), (pk[1], pk[0])) if s >= 0 else ((pk[0], pk[1]),):
            key = (tuple(sorted(pk)), c, v)
            cands[key] = cands.get(key, 0) + 1
    if not cands:
        return []
    keys = list(cands)
    M = np.zeros((len(keys), n)); C = np.array([k[1] for k in keys]); V = np.array([k[2] for k in keys])
    for i, k in enumerate(keys):
        M[i, list(k[0])] = 1
    tp = team_points(M, C, V, ev)
    mean, p90, p25 = tp.mean(1), np.percentile(tp, 90, axis=1), np.percentile(tp, 25, axis=1)
    z = lambda x: (x - x.mean()) / (x.std() + 1e-9)
    score = {'Safe': z(mean), 'Upside': z(p90), 'Balanced': 0.5 * z(mean) + 0.5 * z(p90)}
    seq = ['Safe', 'Balanced', 'Upside']
    order = {lab: list(np.argsort(-score[lab])) for lab in seq}
    chosen, labels = [], []
    ov = max_overlap
    while len(chosen) < min(n_teams, len(keys)) and ov <= 11:
        progress = False
        for lab in seq:
            if len(chosen) >= n_teams:
                break
            for i in order[lab]:
                if i in chosen:
                    continue
                if any((M[i] * M[j]).sum() > ov or (C[i] == C[j] and V[i] == V[j] and ov < 10) for j in chosen):
                    continue
                chosen.append(i); labels.append(lab); progress = True
                break
        if not progress:
            ov += 1
    return [dict(p=[int(j) for j in np.where(M[i] > 0)[0]], c=int(C[i]), vc=int(V[i]), label=lab,
                 exp=round(float(mean[i]), 1), p90=round(float(p90[i]), 1), p25=round(float(p25[i]), 1))
            for i, lab in zip(chosen, labels)]


def hindsight_best(pts, roles, side):
    role_idx = np.array([ROLES.index(r) if r in ROLES else 1 for r in roles]); side = np.asarray(side, int)
    pk = best_legal(np.asarray(pts, float), role_idx, side, feasible_mins(role_idx, side))
    if pk is None:
        return [], float('nan')
    pk = sorted(pk, key=lambda j: -pts[j])
    return pk, float(sum(pts[j] for j in pk) + pts[pk[0]] + 0.5 * pts[pk[1]])
