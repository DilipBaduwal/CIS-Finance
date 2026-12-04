"""Run only Stage 2 from saved Stage 1 Neon records for one company."""
import argparse, sys, uuid
from pathlib import Path
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
import psycopg
ROOT=Path(__file__).resolve().parents[1]; sys.path.insert(0,str(ROOT/'src')); sys.path.insert(0,str(ROOT/'scripts'))
from cis_fin.settings import Settings
from cis_fin.postgres import secure_postgres_dsn
from run_company_ai_initiatives_workflow import synthesize, similar

def main():
 p=argparse.ArgumentParser(); p.add_argument('--company-id',required=True); p.add_argument('--company-name',required=True); p.add_argument('--output',required=True); args=p.parse_args(); settings=Settings.from_env(); dsn=secure_postgres_dsn(settings.database_url)
 with psycopg.connect(dsn,connect_timeout=15) as db:
  with db.cursor() as cur:
   cur.execute("""SELECT model,review_mode,chunk_id::text,page_start,page_end,chunk_index,topic,initiative,activity,stage,score,confidence,evidence_quote,rationale,abstention_reason,started_at_utc,ended_at_utc,elapsed_seconds,chunk_text FROM company_ai_initiative_stage1 WHERE company_id=%s AND model=%s ORDER BY chunk_index,review_mode,chunk_id""",(args.company_id,settings.ollama_model)); rows=cur.fetchall()
 if not rows: raise SystemExit('No saved Stage 1 rows found')
 records=[]
 for r in rows:
  records.append({'mode':r[1],'chunk_id':r[2],'page_start':r[3],'page_end':r[4],'chunk_index':r[5],'topic':r[6] or 'Unclassified AI initiative','initiative':r[7] or '','activity':r[8] or '','stage':r[9] or '','score':r[10],'confidence':r[11],'evidence_quote':r[12] or '','rationale':r[13] or '','chunk_text':r[18]})
 groups=[]
 for x in records:
  if not x['initiative'] and not x['evidence_quote']: continue
  g=next((g for g in groups if similar(x['topic'],g[0]['topic'])),None)
  if g is None: groups.append([x])
  else: g.append(x)
 print(f'{args.company_name}: {len(rows)} Stage 1 rows -> {len(groups)} Stage 2 topics',flush=True)
 wb=Workbook(); ws=wb.active; ws.title='Stage 2 topic scores'; ws.append(['Topic ID','Topic','Final status','Final score','Confidence','Rationale','Implementation pages','Stage 1 chunk IDs','Page ranges','Evidence'])
 with psycopg.connect(dsn,connect_timeout=15) as db:
  with db.cursor() as cur:
   cur.execute('DELETE FROM company_ai_initiative_stage2 WHERE company_id=%s AND model=%s',(args.company_id,settings.ollama_model))
   for n,g in enumerate(groups,1):
    topic=g[0]['topic']; print(f'[{n}/{len(groups)}] synthesizing {topic}',flush=True)
    try: summary=synthesize(settings,topic,g)
    except Exception as e: summary={'final_status':'unclear','final_score':0,'confidence':0,'rationale':f'Synthesis failed: {type(e).__name__}: {e}','implementation_pages':[]}
    tid=str(uuid.uuid4()); cur.execute("""INSERT INTO company_ai_initiative_stage2(topic_id,company_id,company_name,model,topic,final_status,final_score,confidence,final_rationale,implementation_pages) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",(tid,args.company_id,args.company_name,settings.ollama_model,topic,summary.get('final_status'),summary.get('final_score'),summary.get('confidence'),summary.get('rationale'),summary.get('implementation_pages',[])))
    ws.append([tid,topic,summary.get('final_status'),summary.get('final_score'),summary.get('confidence'),summary.get('rationale'),'\n'.join(summary.get('implementation_pages',[])),'\n'.join(dict.fromkeys(x['chunk_id'] for x in g)),'\n'.join(f"{x['page_start']}-{x['page_end']}" for x in g),'\n'.join(f"[{x['mode']}] {x['evidence_quote']}" for x in g if x['evidence_quote'])])
   db.commit()
 for c in ws[1]: c.font=Font(bold=True,color='FFFFFF'); c.fill=PatternFill('solid',fgColor='1F4E78')
 ws.freeze_panes='A2'; ws.auto_filter.ref=ws.dimensions
 for i,w in enumerate([38,50,18,12,14,90,22,45,25,100],1): ws.column_dimensions[get_column_letter(i)].width=w
 for row in ws.iter_rows(min_row=2):
  for c in row: c.alignment=Alignment(vertical='top',wrap_text=True)
 out=ROOT/args.output; out.parent.mkdir(parents=True,exist_ok=True); wb.save(out); print(f'Saved {out}',flush=True)
if __name__=='__main__': main()
