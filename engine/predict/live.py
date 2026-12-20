"""Predictions for upcoming fixtures: point-in-time features (same code as the backtest) + saved LightGBM models.

Variants (same as the backtest):
  post : confirmed playing XI of both teams known (after the toss)  -> post models (+ toss / bat-first)
  pre  : no XI yet -> candidates = announced squad (or, without a squad, everyone in the team's last 5 XIs);
         'expected points' already includes the chance he is not picked (non-playing = 0 pts in training).
Outputs per player: expected Dream11 points, P(50+ pts) = "chance to perform", top-3 plain-language drivers
(LightGBM SHAP contributions grouped by factor family), Best XI (11, max 7 per team, >=1 WK/BAT/AR/BOWL), C/VC.
"""
import os, re, hashlib, numpy as np, pandas as pd, lightgbm as lgb
import features as F
from common import FEATURES, prep

FAMILY = {f: v[0] for f, v in FEATURES.items()}
ROLE_ORDER = ['WK', 'BAT', 'AR', 'BOWL']


def api_role(r):
    r = (r or '').lower()
    if not r:
        return None
    if 'wk' in r or 'keeper' in r:
        return 'WK'
    if 'allrounder' in r or 'all-rounder' in r or 'all rounder' in r:
        return 'AR'
    if 'bowl' in r:
        return 'BOWL'
    if 'bat' in r:
        return 'BAT'
    return None


def infer_role(r):
    bb = r.get('balls_bowled_last5') if pd.notna(r.get('balls_bowled_last5')) else (r.get('balls_bowled_pm') or 0)
    bb = 0 if pd.isna(bb) else bb
    pos = r.get('pos_last5'); pos = 10 if pd.isna(pos) else pos   # 0-based listing order
    if r.get('wk_flag', 0) >= 0.5 and (r.get('catches_pm') or 0) >= 0.5 and bb < 6:
        return 'WK'
    t = F.FG.get('role_bb', 12)   # balls bowled per match that make a bowling option (T20 12, OD 24, MD 36)
    if bb >= t and pos <= 6:
        return 'AR'
    if bb >= t:
        return 'BOWL'
    return 'BAT'


class Predictor:
    def __init__(self, models_dir, con=None):
        import glob
        self.m = {}
        for p in glob.glob(os.path.join(models_dir, '*.txt')):
            self.m[os.path.basename(p)[:-4]] = lgb.Booster(model_file=p)
        self.con = con or F.con_()
        fp, ctx, sty = F.load_inputs(self.con)
        self.S = F.build_states(self.con, fp, ctx, sty)
        self.fp = self.S['fp']
        self.last_date = self.fp.mdate.max()

    def extras(self, d, need):
        """add the combined challenger's extra point-in-time features (combined.EXTRA) to candidate rows."""
        import combined
        unknown = set(need) - set(combined.EXTRA)
        if unknown:
            raise KeyError(f'model needs unknown features {sorted(unknown)[:5]}')
        if getattr(self, '_cb', None) is None:
            self._cb = combined.build(F.PFMT, F.GENDER)
        return combined.attach(d, self._cb)

    def regs(self, variant):
        r = [self.m[k] for k in sorted(self.m) if k.startswith(f'{variant}_reg_s')]
        return r or [self.m[f'{variant}_reg']]   # pre-v2 model dirs

    # ------------------------------------------------------------ candidate rows
    def recent_pool(self, team, before):
        """players in the team's previous 5 matches (strictly before `before`) with sel5/last_lag."""
        t = self.fp[(self.fp.team == team) & (self.fp.mdate < before)]
        mids = t[['match_id', 'mdate']].drop_duplicates().sort_values(['mdate', 'match_id']).match_id.tolist()[-5:][::-1]
        out = {}
        for lag, mid in enumerate(mids, 1):
            for pid in t[t.match_id == mid].player_id:
                o = out.setdefault(pid, {'sel5': 0, 'last_lag': lag})
                o['sel5'] += 1
        return {k: {'sel5': v['sel5'] / 5.0, 'last_lag': v['last_lag']} for k, v in out.items()}

    def rows_for(self, f):
        """f: fixture dict with teams, players per team [{pid, name, role, api_id}], variant."""
        mdate = pd.Timestamp(f['start'][:10])
        if mdate <= self.last_date and not os.environ.get('PREDICT_ASOF'):   # data already has a later match (upcoming games only;
            # backfill.py sets PREDICT_ASOF: features stay strictly before the real past date)
            mdate = self.last_date + pd.Timedelta(days=1)
        mid = 'live_' + f['id']
        rows = []
        for ti, (team, opp) in enumerate([(f['teams'][0], f['teams'][1]), (f['teams'][1], f['teams'][0])]):
            pool = self.recent_pool(team, mdate)
            for k, p in enumerate(f['players'][team]):
                pid = p.get('pid') or ('x_' + hashlib.md5((p.get('api_id') or p['name']).encode()).hexdigest()[:8])
                s = pool.get(pid, {'sel5': 0.0, 'last_lag': np.nan})
                rows.append(dict(match_id=mid, mdate=mdate, player_id=pid, team=team, opp=opp, fmt=f['fmt'], event=f['event'],
                                 venue_key=f.get('venue_key') or 'unknown|unknown', sel5=s['sel5'], last_lag=s['last_lag'],
                                 played=1.0, pts=0.0, pts_bat=0.0, pts_bowl=0.0, pts_field=0.0, runs=0.0, bowl_wkts=0.0,
                                 balls_bowled=0.0, balls_faced=0.0, meta_name=p['name'], meta_role=api_role(p.get('role')), meta_api_id=p.get('api_id'),
                                 meta_ti=ti, meta_mapped=bool(p.get('pid')), xi_pos=float(k) if f.get('xi_ordered') else np.nan))
        return pd.DataFrame(rows)

    def ctx_row(self, f):
        tw = (f.get('toss') or {}).get('winner'); ch = (f.get('toss') or {}).get('choice') or ''
        bf = None
        if tw:
            other = f['teams'][1] if tw == f['teams'][0] else f['teams'][0]
            bf = tw if ch.startswith('bat') else (other if ch.startswith(('bowl', 'field')) else None)
        return dict(match_id='live_' + f['id'], tier=f['tier'], toss_winner_c=tw, bat_first=bf)

    # ------------------------------------------------------------ predict
    def predict(self, fixtures):
        """fixtures: list of dicts with 'variant' in {'post','pre'}; returns {fixture id: DataFrame}"""
        res = {}
        for variant in ('post', 'pre'):
            fs = [f for f in fixtures if f['variant'] == variant]
            if not fs:
                continue
            df = pd.concat([self.rows_for(f) for f in fs], ignore_index=True)
            extra = pd.DataFrame([self.ctx_row(f) for f in fs]).set_index('match_id')
            S = dict(self.S)
            c2 = S['ctx2'].copy()
            S['ctx2'] = pd.concat([c2, extra.reindex(columns=c2.columns)]) if len(c2.columns) else extra
            for c in ('tier', 'toss_winner_c', 'bat_first'):
                S['ctx2'].loc[extra.index, c] = extra[c]
            meta = df[[c for c in df.columns if c.startswith('meta_')]].copy()
            base = F.attach(variant, df.drop(columns=meta.columns), S)
            mu = F.matchups(self.con, base, F.load_sty(), weight_col=None if variant == 'post' else 'sel5')
            d = base.merge(mu, on=['match_id', 'player_id'], how='left')
            d.index = base.index
            d = pd.concat([d, meta], axis=1)
            d = prep(d)
            # post-toss with a usable batting order -> lean + announced XI position model ('post_ord')
            use_ord = variant == 'post' and d.xi_pos.notna().all() and any(k.startswith('post_ord_reg') for k in self.m)
            regs = self.regs('post_ord' if use_ord else variant)
            used = regs + [self.m.get(f'{variant}_{k}') for k in ('clf', 'lt15', 'p30', 'q90')]
            need = {c for b in used if b is not None for c in b.feature_name()} - set(d.columns)
            if need:   # challenger models only (combined.py extra features); production models never need this
                d = self.extras(d, need)
            X = d[regs[0].feature_name()].astype(float)
            d['exp_pts'] = np.mean([r.predict(d[r.feature_name()].astype(float)) for r in regs], axis=0)
            d['meta_model'] = 'post_ord' if use_ord else variant
            for k, col in (('clf', 'p50'), ('lt15', 'p_lt15'), ('p30', 'p30'), ('q90', 'q90')):
                b = self.m.get(f'{variant}_{k}')
                d[col] = b.predict(d[b.feature_name()].astype(float)) if b is not None else np.nan
            d['banker'] = d.p30 - d.p_lt15
            contrib = regs[0].predict(X, pred_contrib=True)
            d['meta_base'] = contrib[:, -1]
            cdf = pd.DataFrame(contrib[:, :-1], columns=regs[0].feature_name(), index=d.index)
            d['meta_drivers'] = [drivers(d.loc[i], cdf.loc[i], variant) for i in d.index]
            for f in fs:
                res[f['id']] = d[d.match_id == 'live_' + f['id']].copy()
        return res


# ---------------------------------------------------------------- plain-language drivers
def _n(v, fmt='{:.0f}'):
    return None if v is None or pd.isna(v) else fmt.format(v)


def phrase(fam, r, sign):
    up = sign > 0
    bb = r.get('balls_bowled_last5')
    if fam == 'Form':
        f10, ewm = r.get('form10'), r.get('form_ewm')
        if pd.isna(f10):
            return f'No recent {F.FG["label"]} matches in our data'
        return f"{'In form' if up else 'Out of form'}: {f10:.0f} pts avg in last 10" + (f" (recent {ewm:.0f})" if pd.notna(ewm) and abs(ewm - f10) >= 6 else '')
    if fam == 'Career':
        if pd.isna(r.get('career_raw')):
            return f'No {F.FG["label"]} history in our data'
        return f"Career: {r['career_raw']:.0f} pts avg over {r['n_prev']:.0f} {F.FG['label']} matches" + ('' if up else ' (modest)')
    if fam == 'Format/competition record':
        n = r.get('ev_n'); v = r.get('ev_pts')
        if pd.isna(n) or n == 0:
            return f"{'Strong' if up else 'Modest'} record in this format ({r.get('fmt_pts', 0):.0f} pts avg)"
        return f"In this competition: {v:.0f} pts avg ({n:.0f} matches)"
    if fam == 'Role/batting position':
        if pd.notna(bb) and bb >= 12:
            return f"Main bowling option: ~{bb / 6:.1f} overs a match" if up else f"Bowls only ~{bb / 6:.1f} overs a match"
        pos = r.get('xi_pos') if pd.notna(r.get('xi_pos')) else r.get('pos_last5')
        if pd.isna(pos):
            return 'Role unclear (little recent data)'
        k = pos + 1
        nobowl = pd.isna(bb) or bb < 6
        if up:
            return f"Bats around #{k:.0f}" + (' (top order: faces the most balls)' if k <= 3.5 else '')
        if nobowl and k <= 4.5:
            return f"Bats #{k:.0f} but no bowling points"
        return f"Bats around #{k:.0f} (fewer balls to score)" + (' and bowls little' if nobowl else '')
    if fam == 'Phase role':
        if pd.notna(r.get('death_bowl_share')) and r.get('death_bowl_share', 0) >= 0.3:
            return f"Death-overs bowler ({100 * r['death_bowl_share']:.0f}% of his balls)"
        if pd.notna(r.get('pp_bat_share')) and r.get('pp_bat_share', 0) >= 0.4:
            return f"Bats in the powerplay ({100 * r['pp_bat_share']:.0f}% of his balls)"
        return 'Phase role ' + ('suits' if up else 'limits') + ' fantasy scoring'
    if fam == 'Venue: pitch':
        par = r.get('venue_par')
        if pd.isna(par):
            return 'New venue in our data'
        sp = r.get('venue_spin_share')
        if r.get('is_spinner', 0) >= 0.5 and pd.notna(sp):
            return f"Venue: spin takes {100 * sp:.0f}% of wickets" + (' (helps him)' if up else '')
        return f"Venue par {par:.0f} ({'high' if par >= 1.06 * F.FG['par'] else 'low' if par <= 0.94 * F.FG['par'] else 'average'}-scoring)"
    if fam == 'Venue: own record':
        n = r.get('ven_n', 0)
        if not n:
            return 'First match at this venue (in our data)'
        return f"At this venue: {r.get('ven_pts_raw', 0):.0f} pts avg in {n:.0f} matches"
    if fam == 'Opposition team':
        if pd.notna(bb) and bb >= 12:
            v = r.get('opp_bat_outpct')
            return f"Opposition batters {'lose wickets often' if up else 'are hard to dismiss'}"
        v = r.get('opp_attack_econ_idx')
        if pd.notna(v):
            return f"Opposition attack {'leaks runs' if up else 'is tight'} ({100 * (v - 1):+.0f}% runs vs avg)"
        return f"Opposition {'concedes' if up else 'restricts'} runs (last 10: {r.get('opp_conceded10', 0):.0f} avg)"
    if fam == 'Vs bowler/batter type':
        if pd.notna(bb) and bb >= 12:
            return f"Opposition batters {'struggle' if up else 'do well'} against his bowling type"
        sh = r.get('opp_spin_share')
        kind = 'spin' if pd.notna(sh) and sh >= 0.5 else 'pace'
        return f"{'Scores well' if up else 'Less comfortable'} vs {kind} (opposition attack {100 * (sh if kind == 'spin' else 1 - sh):.0f}% {kind})" if pd.notna(sh) else \
            f"{'Good' if up else 'Weak'} record vs this attack's bowling types"
    if fam == 'PvP matchup':
        if pd.notna(bb) and bb >= 12:
            n = r.get('pvp_balls_bowl', 0)
            return f"Head-to-head vs these batters ({n:.0f} balls): {'he has the edge' if up else 'they handle him'}"
        n = r.get('pvp_balls_bat', 0)
        return f"Head-to-head vs these bowlers ({n:.0f} balls): {'he has the edge' if up else 'they trouble him'}"
    if fam == 'Experience':
        return f"{r.get('n_prev', 0):.0f} {F.FG['label']} matches of experience" if up else f"Only {r.get('n_prev', 0):.0f} {F.FG['label']} matches in our data"
    if fam == 'Own team':
        return f"Team won {100 * r.get('team_win10', 0):.0f}% of last 10" if pd.notna(r.get('team_win10')) else 'Team form'
    if fam == 'Toss/batting first':
        bf = r.get('bat_first')
        return ('Team bats first' if bf == 1 else 'Team chases' if bf == 0 else 'Toss')
    if fam == 'Home/away':
        return 'Home ground' if r.get('home', 0) >= 0.5 else 'Away from home'
    if fam == 'Selection (pre-toss)':
        k = int(round(r.get('sel5', 0) * 5))
        if up:
            return (f"In the team's latest XI (played {k} of the last 5)" if r.get('last_lag') == 1
                    else f"Played {k} of the team's last 5 matches")
        if k == 0:
            return "Not in the team's last 5 XIs (may not play)"
        return f"Missed {5 - k} of the team's last 5 matches (may not play)"
    if fam == 'Rest/days since last match':
        ds = r.get('days_since', 0)
        if pd.isna(ds):
            return f'No previous {F.FG["label"]} match in our data'
        return f"Active: last {F.FG['label']} match {ds:.0f} days ago" if up else f"Last {F.FG['label']} match was {ds:.0f} days ago"
    if fam == 'Competition level':
        return 'Competition level'
    return fam


def drivers(r, c, variant, k=3):
    fam = c.groupby([FAMILY.get(f, 'Other') for f in c.index]).sum()
    fam = fam.drop(labels=['Competition level'], errors='ignore')
    fam = fam[fam.abs() >= 0.3]
    fam = fam.reindex(fam.abs().sort_values(ascending=False).index)
    out = []
    for name, v in fam.head(k).items():
        try:
            t = phrase(name, r, v)
        except Exception:
            t = name
        out.append({'t': t, 's': 1 if v > 0 else -1, 'v': round(float(v), 1), 'f': name})
    return out


# ---------------------------------------------------------------- Best XI
def best_xi(d, col='exp_pts', max_team=7):
    d = d.sort_values(col, ascending=False)
    roles = d['role']
    pick, cnt = [], {}
    for i, t in zip(d.index, d.meta_ti):
        if cnt.get(t, 0) < max_team and len(pick) < 11:
            pick.append(i); cnt[t] = cnt.get(t, 0) + 1
    for role in ROLE_ORDER:   # repair: at least one of each role
        if any(roles[i] == role for i in pick):
            continue
        cand = [i for i in d.index if i not in pick and roles[i] == role]
        for ci in cand:
            rc = pd.Series([roles[i] for i in pick]).value_counts()
            out_opts = [i for i in reversed(pick) if rc.get(roles[i], 0) > 1 and
                        (d.at[ci, 'meta_ti'] == d.at[i, 'meta_ti'] or sum(d.at[j, 'meta_ti'] == d.at[ci, 'meta_ti'] for j in pick) < max_team)]
            if out_opts:
                pick.remove(out_opts[0]); pick.append(ci)
                break
    pick = sorted(pick, key=lambda i: -d.at[i, col])
    return pick
