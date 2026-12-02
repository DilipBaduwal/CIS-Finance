"""Run the two-stage AI workflow for one of five non-overlapping company shards."""
import argparse, re, subprocess, sys
from pathlib import Path
import psycopg

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from cis_fin.postgres import secure_postgres_dsn
from cis_fin.settings import Settings

def safe_name(value):
    return re.sub(r'[^a-z0-9]+','_',value.lower()).strip('_')

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--shard',required=True,type=int,help='0 through 4')
    p.add_argument('--shards',default=5,type=int)
    p.add_argument('--model',default=None)
    args=p.parse_args()
    if args.shards != 5 or args.shard < 0 or args.shard >= args.shards:
        raise SystemExit('--shard must be 0..4 and --shards must be 5')
    settings=Settings.from_env()
    with psycopg.connect(secure_postgres_dsn(settings.database_url),connect_timeout=15) as con:
        with con.cursor() as cur:
            cur.execute("""SELECT c.company_id::text,c.company_name
              FROM companies c
              WHERE lower(coalesce(c.industry,'')) LIKE '%health%'
                 OR lower(coalesce(c.industry,'')) LIKE '%pharma%'
              ORDER BY lower(c.company_name),c.company_id""")
            companies=cur.fetchall()
    assigned=[row for i,row in enumerate(companies) if i % args.shards == args.shard]
    print(f'Shard {args.shard+1}/{args.shards}: {len(assigned)} of {len(companies)} companies',flush=True)
    python=sys.executable
    model=args.model or settings.ollama_model
    for n,(company_id,company_name) in enumerate(assigned,1):
        filename=f"{safe_name(company_name)}_ai_initiatives.xlsx"
        command=[python,'-u',str(ROOT/'scripts'/'run_company_ai_initiatives_workflow.py'),
                 '--company-id',company_id,'--company-name',company_name,'--output',
                 f'artifacts/healthcare_offline_results/{filename}']
        env=dict(__import__('os').environ,OLLAMA_MODEL=model,PYTHONPATH=str(ROOT/'src'))
        print(f'[{n}/{len(assigned)}] START {company_name} ({company_id})',flush=True)
        result=subprocess.run(command,cwd=ROOT,env=env)
        if result.returncode:
            print(f'[{n}/{len(assigned)}] FAILED {company_name} exit={result.returncode}; continuing',flush=True)
        else:
            print(f'[{n}/{len(assigned)}] DONE {company_name}',flush=True)

if __name__=='__main__': main()
