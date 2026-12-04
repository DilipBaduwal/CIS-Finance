"""Export expanded-RAG candidate chunks for the frozen 132-company list."""
import argparse, json, re, sys
from pathlib import Path
import psycopg
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
ROOT=Path(__file__).resolve().parents[1]; sys.path.insert(0,str(ROOT/'src')); sys.path.insert(0,str(ROOT/'scripts'))
from cis_fin.settings import Settings
from cis_fin.postgres import secure_postgres_dsn
from extract_company_ai_initiatives import RETRIEVAL_TERMS

def safe(x): return re.sub(r'[^a-z0-9]+','_',x.lower()).strip('_')
def clean(x): return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]','',x) if isinstance(x,str) else x

def main():
 p=argparse.ArgumentParser(); p.add_argument('--shard',type=int,default=None); p.add_argument('--shards',type=int,default=1); p.add_argument('--company-list',default='artifacts/healthcare_companies_132_live_postgres.xlsx'); p.add_argument('--output-dir',default='artifacts/healthcare_rag_132'); args=p.parse_args()
 if args.shards<1 or args.shard is not None and not 0<=args.shard<args.shards: raise SystemExit('Invalid shard')
 from openpyxl import load_workbook
 sheet=load_workbook(ROOT/args.company_list,read_only=True,data_only=True).active; all_companies=[(str(r[0]),str(r[1])) for r in sheet.iter_rows(min_row=2,values_only=True) if r[0] and r[1]]
 if len(all_companies)!=132: raise SystemExit(f'Expected 132 companies, found {len(all_companies)}')
 companies=all_companies if args.shard is None else [x for i,x in enumerate(all_companies) if i%args.shards==args.shard]
 settings=Settings.from_env(); outdir=ROOT/args.output_dir; outdir.mkdir(parents=True,exist_ok=True); all_records=[]; print(f'RAG export: {len(companies)} companies; expanded retrieval only; no Ollama calls',flush=True)
 with psycopg.connect(secure_postgres_dsn(settings.database_url),connect_timeout=15) as db:
  with db.cursor() as cur:
   for n,(cid,name) in enumerate(companies,1):
    cur.execute("SELECT chunk_id::text,page_start,page_end,chunk_index,chunk_text FROM chunks WHERE company_id=%s ORDER BY chunk_index,page_start,chunk_id",(cid,)); rows=cur.fetchall(); selected=[r for r in rows if RETRIEVAL_TERMS.search(r[4] or '')]
    records=[{'company_id':cid,'company_name':name,'chunk_id':r[0],'page_start':r[1],'page_end':r[2],'chunk_index':r[3],'retrieval_method':'expanded_rag_terms','chunk_text':r[4]} for r in selected]
    all_records.extend(records)
    stem=safe(name)+'_rag_candidates'; (outdir/(stem+'.json')).write_text(json.dumps(records,ensure_ascii=False,indent=2))
    wb=Workbook(); ws=wb.active; ws.title='RAG candidates'; ws.append(['Company ID','Company name','Chunk ID','Page start','Page end','Chunk index','Retrieval method','Chunk text'])
    for x in records: ws.append([x['company_id'],x['company_name'],x['chunk_id'],x['page_start'],x['page_end'],x['chunk_index'],x['retrieval_method'],clean(x['chunk_text'])])
    for c in ws[1]: c.font=Font(bold=True,color='FFFFFF'); c.fill=PatternFill('solid',fgColor='1F4E78'); c.alignment=Alignment(wrap_text=True)
    ws.freeze_panes='A2'; ws.auto_filter.ref=ws.dimensions
    for i,w in enumerate([40,42,40,12,12,14,22,120],1): ws.column_dimensions[get_column_letter(i)].width=w
    for row in ws.iter_rows(min_row=2):
     for c in row: c.alignment=Alignment(vertical='top',wrap_text=True)
    wb.save(outdir/(stem+'.xlsx')); print(f'[{n}/{len(companies)}] {name}: {len(selected)}/{len(rows)} candidates',flush=True)
 if args.shard is None:
  (outdir/'healthcare_132_rag_candidates.json').write_text(json.dumps(all_records,ensure_ascii=False,indent=2))
  wb=Workbook(); ws=wb.active; ws.title='All RAG candidates'; ws.append(['Company ID','Company name','Chunk ID','Page start','Page end','Chunk index','Retrieval method','Chunk text'])
  for x in all_records: ws.append([x['company_id'],x['company_name'],x['chunk_id'],x['page_start'],x['page_end'],x['chunk_index'],x['retrieval_method'],clean(x['chunk_text'])])
  ws.freeze_panes='A2'; ws.auto_filter.ref=ws.dimensions
  for i,w in enumerate([40,42,40,12,12,14,22,120],1): ws.column_dimensions[get_column_letter(i)].width=w
  for c in ws[1]: c.font=Font(bold=True,color='FFFFFF'); c.fill=PatternFill('solid',fgColor='1F4E78')
  wb.save(outdir/'healthcare_132_rag_candidates.xlsx')
  print(f'TOTAL RAG-QUALIFIED CHUNKS: {len(all_records)}',flush=True)
 print(f'Completed shard {args.shard if args.shard is not None else "all"}',flush=True)
if __name__=='__main__': main()
