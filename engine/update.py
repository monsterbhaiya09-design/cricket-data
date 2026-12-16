"""Daily incremental update: merge a Cricsheet 'recently added' zip into data/db/*.parquet.
Usage: python engine/update.py <recent.zip>
"""
import sys, subprocess, duckdb, os
Z = sys.argv[1]
subprocess.run([sys.executable, 'engine/ingest.py', Z, 'data/new'], check=True)
c = duckdb.connect()
for t in ['matches', 'match_players', 'deliveries']:
    new = f'data/new/{t}.parquet'
    if not os.path.exists(new): continue
    c.execute(f"""copy (select * from read_parquet('data/db/{t}.parquet') where match_id not in (select match_id from read_parquet('data/new/matches.parquet'))
      union all by name select * from read_parquet('{new}')) to 'data/db/{t}.tmp.parquet' (format parquet, compression zstd)""")
    os.replace(f'data/db/{t}.tmp.parquet', f'data/db/{t}.parquet')
n = c.execute("select count(*), max(date) from 'data/db/matches.parquet'").fetchone()
print('matches now', n)
