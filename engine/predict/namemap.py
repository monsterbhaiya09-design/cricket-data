"""Map CricketData.org player names (+ team) to Cricsheet player_id.

Sources: Cricsheet register people.csv (name, unique_name) + names.csv (aliases, often the full name),
optionally Wikipedia titles from player_styles.source ("wikipedia:<title>"), and team context
(who played for this team recently in our data).
Order: cached api_id -> exact alias in team pool -> initials+surname in team pool -> fuzzy in team pool ->
exact alias among all recently active men's T20 players (unique) -> unmatched.
"""
import re, unicodedata, datetime as dt
import pandas as pd
try:
    from rapidfuzz import fuzz
    _ratio = lambda a, b: fuzz.token_sort_ratio(a, b)
except Exception:  # pragma: no cover
    from difflib import SequenceMatcher
    _ratio = lambda a, b: 100 * SequenceMatcher(None, ' '.join(sorted(a.split())), ' '.join(sorted(b.split()))).ratio()

SPELL = {'muhammad': 'mohammad', 'mohammed': 'mohammad', 'muhammed': 'mohammad', 'mohamed': 'mohammad', 'mohd': 'mohammad',
         'md': 'mohammad', 'mohamad': 'mohammad', 'mahmudul': 'mahmudul', 'mohammadullah': 'mohammadullah'}
PARTICLES = {'de', 'du', 'van', 'der', 'von', 'ul', 'al', 'el', 'bin', 'den', 'le', 'la'}


def norm(s):
    s = unicodedata.normalize('NFKD', str(s or '')).encode('ascii', 'ignore').decode()
    s = re.sub(r'\((c|wk|vc|capt|captain)\)|\bjnr\b|\bjr\b|\bsnr\b|\bsr\b', ' ', s.lower())
    s = re.sub(r"[^a-z ]+", ' ', s.replace("'", ''))
    return ' '.join(SPELL.get(t, t) for t in s.split())


def surname_variants(n):
    t = n.split()
    if not t:
        return set()
    out = {t[-1]}
    if len(t) >= 2:
        out.add(' '.join(t[-2:]))
    if len(t) >= 3 and t[-3] in PARTICLES:
        out.add(' '.join(t[-3:]))
    return out


def initials_key(cs_name):
    """Cricsheet style 'MS Dhoni' / 'AB de Villiers' -> ('ms', 'dhoni' | 'de villiers')"""
    t = norm(cs_name).split()
    if len(t) < 2:
        return None
    if len(t[0]) <= 3 and t[0].isalpha() and t[0] not in PARTICLES:
        return t[0], ' '.join(t[1:])
    return None


class NameMapper:
    def __init__(self, people_csv, names_csv, fp, styles=None, use_wiki=True, gender='male'):
        ppl = pd.read_csv(people_csv, usecols=['identifier', 'name', 'unique_name'], dtype=str)
        al = [ppl[['identifier', 'name']], ppl[['identifier', 'unique_name']].rename(columns={'unique_name': 'name'})]
        try:
            al.append(pd.read_csv(names_csv, dtype=str)[['identifier', 'name']])
        except Exception:
            pass
        if use_wiki and styles is not None and 'source' in styles:
            w = styles[styles.source.fillna('').str.startswith('wikipedia:')]
            al.append(pd.DataFrame({'identifier': w.player_id, 'name': w.source.str[10:].str.replace(r'\s*\(.*\)$', '', regex=True)}))
        a = pd.concat(al).dropna()
        a['n'] = a.name.map(norm)
        a = a[a.n.str.len() > 0].drop_duplicates(['identifier', 'n'])
        self.alias = a.groupby('identifier').n.apply(set).to_dict()
        self.cs_name = ppl.set_index('identifier').name.to_dict()
        m = fp[fp.gender == gender] if 'gender' in fp else fp
        m = m[['player_id', 'team', 'mdate']]
        last = m.groupby(['team', 'player_id']).mdate.max().reset_index()
        self.team_pool = {t: g.sort_values('mdate', ascending=False) for t, g in last.groupby('team')}
        cut = m.mdate.max() - pd.Timedelta(days=730)
        self.active = set(m[m.mdate >= cut].player_id)
        idx = {}
        for pid in self.active:
            for n in self.alias.get(pid, ()):
                idx.setdefault(n, set()).add(pid)
        self.global_idx = idx
        bs = {}
        for pid in self.active:
            ik = initials_key(self.cs_name.get(pid, ''))
            if ik:
                bs.setdefault(ik[1], set()).add(pid)
        self.by_surname = bs

    def match(self, api_name, team, recent_days=1460):
        q = norm(api_name)
        if not q:
            return None, 'empty', 0
        pool = self.team_pool.get(team)
        cands = []
        if pool is not None:
            cut = pool.mdate.max() - pd.Timedelta(days=recent_days)
            cands = list(pool[pool.mdate >= cut].player_id) or list(pool.player_id)
        # a) exact alias in team pool
        hit = [p for p in cands if q in self.alias.get(p, ())]
        if len(hit) == 1:
            return hit[0], 'exact_team', 100
        if len(hit) > 1:
            return hit[0], 'exact_team_recent', 95   # pool sorted by last match: most recent first
        # b) initials + surname in team pool
        qt = q.split()
        if len(qt) >= 2:
            sv = surname_variants(q)
            hit = []
            for p in cands:
                ik = initials_key(self.cs_name.get(p, ''))
                if ik and ik[1] in sv and ik[0][0] == qt[0][0]:
                    hit.append(p)
            if len(hit) == 1:
                return hit[0], 'initials_team', 90
        # c) fuzzy in team pool
        sc = sorted(((max((_ratio(q, n) for n in self.alias.get(p, ())), default=0), p) for p in cands), reverse=True)
        if sc and sc[0][0] >= 86 and (len(sc) == 1 or sc[0][0] - sc[1][0] >= 5):
            return sc[0][1], 'fuzzy_team', int(sc[0][0])
        # d) unique exact alias among active players (moved team / new to this team in our data)
        g = self.global_idx.get(q, set())
        if len(g) == 1:
            return next(iter(g)), 'exact_global', 85
        # e) subset name in team pool ('Irfan Khan Niazi' ~ 'Irfan Khan'), both >= 2 tokens, unique
        qs = set(qt)
        hit = {p for p in cands for n in self.alias.get(p, ()) if len(n.split()) >= 2 and len(qt) >= 2
               and (set(n.split()) <= qs or qs <= set(n.split()))}
        if len(hit) == 1:
            return hit.pop(), 'subset_team', 80
        # f) initials + surname among all active players, unique
        if len(qt) >= 2:
            sv = surname_variants(q)
            hit = set()
            for sname in sv:
                for p in self.by_surname.get(sname, ()):
                    ik = initials_key(self.cs_name.get(p, ''))
                    if ik and ik[0][0] == qt[0][0]:
                        hit.add(p)
            if len(hit) == 1:
                return hit.pop(), 'initials_global', 75
        return None, 'unmatched', int(sc[0][0]) if sc else 0
