"""Copy one batch's chunks from the shared database (read-only) into the local PostgreSQL.

Usage:  .venv/bin/python scripts/copy_batch_chunks_local.py 3
Safe to rerun: chunks already in the local database are skipped.
"""
import json
import sys
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from cis_fin.postgres import secure_postgres_dsn  # noqa: E402
from cis_fin.settings import Settings  # noqa: E402

LOCAL = "postgresql://cisfin:cisfin_local@127.0.0.1:55432/cisfin_local"


def main():
    batch = sys.argv[1] if len(sys.argv) > 1 else sys.exit("usage: copy_batch_chunks_local.py <batch number>")
    path = ROOT / "artifacts/healthcare_rag_132/four_batches_excluding_max/batch_{}_companies.json".format(batch)
    ids = [c["company_id"] for c in json.loads(path.read_text())]
    print("Batch {}: {} companies; reading chunks from the shared database (read-only)...".format(batch, len(ids)), flush=True)
    remote = psycopg.connect(secure_postgres_dsn(Settings.from_env().database_url), connect_timeout=15)
    remote.read_only = True
    with remote.cursor() as cur:
        cur.execute("SELECT chunk_id::text, company_id::text, page_start, page_end, chunk_index, chunk_text "
                    "FROM chunks WHERE company_id = ANY(%s::uuid[])", (ids,))
        rows = cur.fetchall()
    remote.close()
    print("Fetched {} chunks; writing to local database...".format(len(rows)), flush=True)
    with psycopg.connect(LOCAL) as con, con.cursor() as cur:
        cur.execute("""CREATE TABLE IF NOT EXISTS chunks (chunk_id uuid PRIMARY KEY, company_id uuid NOT NULL,
            page_start integer, page_end integer, chunk_index integer NOT NULL, chunk_text text NOT NULL)""")
        cur.execute("CREATE INDEX IF NOT EXISTS chunks_company ON chunks(company_id)")
        cur.executemany("INSERT INTO chunks VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (chunk_id) DO NOTHING", rows)
        con.commit()
        cur.execute("SELECT count(DISTINCT company_id) FROM chunks WHERE company_id = ANY(%s::uuid[])", (ids,))
        found = cur.fetchone()[0]
    print("Done: {}/{} batch {} companies now have chunks in the local database.".format(found, len(ids), batch))


if __name__ == "__main__":
    main()
