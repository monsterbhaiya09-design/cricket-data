# Daily learning (2027-01-02)

Scored matches in the archive (last 60 days): 142 (231 snapshots). Live = published before the start; backfill = made afterwards from pre-match data only.

## Kya seekha

- Lineup ke baad Best XI 6.81/11 (89 matches) vs lineup se pehle 5.82/11 (142) - playing XI pata hone se fark padta hai.
- Lineup se pehle ki picks mein 13% players khele hi nahi (1562 picks) - squad/XI news sabse bada sudhaar hai.
- Top-11 scorers mein se batters sabse kam pakde: 45% (971).
- Best possible team ke jo players hum chooke: 16% hamare pool mein the hi nahi, 33% 12-15th rank par the (kareeb), 51% neeche.
- Sabse achha: Men's T20 (baad) 7.02/11 (46); sabse kamzor: Women's T20 (pehle) 5.38/11 (13).
- Yeh sab measured hai (archive ke matches par); chhote samples mein 1/11 ka fark normal noise hai.

## Best XI hits/11 by snapshot

| group | n | hits/11 | se |
|---|---|---|---|
| backfill|post | 89 | 6.81 | 0.13 |
| backfill|pre | 89 | 5.96 | 0.15 |
| live|pre | 53 | 5.6 | 0.21 |
| MD_female|post | 1 | 6.0 | - |
| MD_female|pre | 1 | 6.0 | - |
| MD_male|post | 6 | 6.83 | 0.31 |
| MD_male|pre | 7 | 6.57 | 0.57 |
| OD_female|post | 3 | 6.0 | 0.58 |
| OD_female|pre | 7 | 5.43 | 0.3 |
| OD_male|post | 26 | 6.58 | 0.3 |
| OD_male|pre | 31 | 5.94 | 0.25 |
| T20_female|post | 7 | 6.71 | 0.42 |
| T20_female|pre | 13 | 5.38 | 0.38 |
| T20_male|post | 46 | 7.02 | 0.17 |
| T20_male|pre | 83 | 5.82 | 0.17 |
| ?|pre | 7 | 5.57 | 0.48 |
| club|post | 29 | 6.72 | 0.19 |
| club|pre | 49 | 5.84 | 0.24 |
| international|post | 60 | 6.85 | 0.17 |
| international|pre | 86 | 5.84 | 0.15 |

## Roles (players who played)

| role | n (post) | actual - expected | our XI picks in top 11 | top-11 scorers we picked |
|---|---|---|---|---|
| WK | 128 | -4.8 (-9%) | 0.406 | 0.75 |
| BAT | 990 | +1.8 (+4%) | 0.547 | 0.452 |
| AR | 276 | -3.5 (-5%) | 0.632 | 0.908 |
| BOWL | 601 | -1.1 (-2%) | 0.571 | 0.591 |

## Missed hindsight-best players (n=1067)

not in our pool 0.157, ranked 12-15 0.334, ranked 16+ 0.51

## Venues (3+ scored matches)

| venue | n | hits/11 |
|---|---|---|
| bellerive oval | 3 | 3.67 |
| hagley oval | 3 | 5.0 |
| ? | 25 | 5.16 |
| perth stadium | 5 | 5.2 |
| st george s park | 4 | 5.25 |
| windsor park | 8 | 5.38 |
| dubai international cricket stadium | 11 | 5.91 |
| mulpani cricket ground | 24 | 6.12 |
| terdthai cricket ground | 4 | 6.25 |
| vidarbha cricket association ground | 4 | 6.5 |
| tribhuvan university international cricket ground | 24 | 6.62 |
| eden park outer oval | 3 | 6.67 |
| sharjah cricket stadium | 7 | 6.71 |
| saxton oval | 4 | 6.75 |
| zayed cricket stadium | 12 | 6.75 |
| gelephu international cricket ground | 24 | 6.96 |
| mrc cricket oval | 8 | 7.0 |
| university oval | 4 | 7.0 |
| vidarbha cricket association stadium | 6 | 7.0 |
| udayana cricket ground | 10 | 7.2 |
| bay oval | 3 | 7.33 |

## Weekly model check (champion vs challenger)

```
{
 "checked_at": "2027-01-02T06:55:21Z",
 "min_n": 30,
 "rule": "promote if n>=30 and diff > 2*se",
 "groups": {
  "T20_male": {
   "decision": "keep",
   "n": 24,
   "since": "2026-12-21",
   "champion": 6.62,
   "challenger": 6.58,
   "diff": -0.042,
   "se": 0.073,
   "why": "too few unseen matches"
  },
  "T20_female": {
   "decision": "keep",
   "n": 14,
   "since": "2026-12-15",
   "champion": 7.36,
   "challenger": 7.43,
   "diff": 0.071,
   "se": 0.071,
   "why": "too few unseen matches"
  },
  "OD_male": {
   "decision": "keep",
   "n": 0,
   "why": "only 0 unseen matches since 2026-12-21"
  },
  "OD_female": {
   "decision": "keep",
   "n": 1,
   "why": "only 1 unseen matches since 2026-12-21"
  },
  "MD_male": {
   "decision": "keep",
   "n": 2,
   "why": "only 2 unseen matches since 2026-12-17"
  },
  "MD_female": {
   "decision": "skip",
   "why": "no champion or challenger model"
  }
 },
 "promote": []
}
```
