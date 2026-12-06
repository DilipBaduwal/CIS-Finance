"""Classify JEV chunks and merge genuine AI initiatives by company/topic."""
import argparse, json, re, sys
from pathlib import Path
from openpyxl import load_workbook, Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
ROOT=Path(__file__).resolve().parents[1]; sys.path.insert(0,str(ROOT/'src')); sys.path.insert(0,str(ROOT/'scripts'))
from cis_fin.settings import Settings
from run_company_ai_initiatives_workflow import ask, synthesize, similar

def main():
 p=argparse.ArgumentParser(); p.add_argument('--input',required=True); p.add_argument('--output',required=True); p.add_argument('--company-name',default='Unknown company'); p.add_argument('--min-probability',type=float,default=None); p.add_argument('--shard',type=int,default=None); p.add_argument('--shards',type=int,default=1); args=p.parse_args(); settings=Settings.from_env()
 if args.shard is not None and not 0 <= args.shard < args.shards: raise SystemExit('Invalid shard')
 wb=load_workbook(args.input,read_only=True,data_only=True)
 sheet=(wb['Chunks'] if args.min_probability is not None and 'Chunks' in wb.sheetnames else wb['AI chunks (0.5)'] if 'AI chunks (0.5)' in wb.sheetnames else wb['Jev Part A'] if 'Jev Part A' in wb.sheetnames else wb.active)
 headers=[c.value for c in next(sheet.iter_rows())]; ix={h:i for i,h in enumerate(headers)}
 required=['chunk_id','page_start','page_end','chunk_text']
 if any(x not in ix for x in required): raise SystemExit('Input must contain chunk_id, page_start, page_end, chunk_text')
 rows=list(sheet.iter_rows(min_row=2,values_only=True))
 if args.min_probability is not None:
  prob_col=ix.get('jev_ai_probability')
  rows=[r for r in rows if prob_col is not None and float(r[prob_col] or 0) > args.min_probability]
 company_col=ix.get('company_name'); companies={str(r[company_col]) if company_col is not None and r[company_col] else args.company_name for r in rows}; print(f'Loaded {len(rows)} chunks for {len(companies)} companies (probability > {args.min_probability})',flush=True)
 if args.shard is not None:
  selected=sorted(companies); allowed=set(selected[args.shard::args.shards]); rows=[r for r in rows if (str(r[company_col]) if company_col is not None and r[company_col] else args.company_name) in allowed]; companies=allowed; print(f'Shard {args.shard+1}/{args.shards}: {len(rows)} chunks for {len(companies)} companies',flush=True)
 records=[]
 for n,r in enumerate(rows,1):
  text=r[ix['chunk_text']] or ''; company=str(r[company_col]) if company_col is not None and r[company_col] else args.company_name
  for mode in ('strict','lenient'):
   try:
    result=ask(settings,text,mode)
   except Exception as exc:
    print(f'  {mode} rejected {r[ix["chunk_id"]]}: {type(exc).__name__}: {exc}',flush=True)
    result={'initiatives':[],'abstention_reason':f'{type(exc).__name__}: {exc}'}
   for item in result.get('initiatives',[]): records.append({**item,'company_name':company,'mode':mode,'chunk_id':str(r[ix['chunk_id']]),'page_start':r[ix['page_start']],'page_end':r[ix['page_end']],'chunk_text':text})
  print(f'[{n}/{len(rows)}] reviewed {r[ix["chunk_id"]]}',flush=True)
 groups=[]
 for x in records:
  g=next((g for g in groups if g[0]['company_name']==x['company_name'] and similar(g[0].get('topic',''),x.get('topic',''))),None)
  if g is None: groups.append([x])
  else:g.append(x)
 out=Path(args.output); out.parent.mkdir(parents=True,exist_ok=True); result=[]
 for n,g in enumerate(groups,1):
  summary=synthesize(settings,g[0].get('topic',''),g); result.append({'company_name':g[0]['company_name'],'topic':g[0].get('topic',''),'summary':summary,'evidence':g})
  print(f'Topic [{n}/{len(groups)}] {g[0]["company_name"]}: {g[0].get("topic","")}',flush=True)
 out.with_suffix('.json').write_text(json.dumps(result,ensure_ascii=False,indent=2,default=str))
 x=Workbook(); ws=x.active; ws.title='Unique AI topics'; ws.append(['Company','Topic','Final status','Final score','Confidence','Rationale','Implementation pages','Evidence chunks','Page ranges','Evidence quotes'])
 for z in result:
  g=z['evidence']; s=z['summary']; ws.append([z['company_name'],z['topic'],s.get('final_status'),s.get('final_score'),s.get('confidence'),s.get('rationale'),'\n'.join(s.get('implementation_pages',[])),'\n'.join(x['chunk_id'] for x in g),'\n'.join(f"{x['page_start']}-{x['page_end']}" for x in g),'\n'.join(f"[{x['mode']}] {x.get('evidence_quote','')}" for x in g)])
 for c in ws[1]: c.font=Font(bold=True,color='FFFFFF'); c.fill=PatternFill('solid',fgColor='1F4E78')
 ws.freeze_panes='A2'; ws.auto_filter.ref=ws.dimensions
 for i,w in enumerate([38,50,18,12,14,90,22,50,24,100],1): ws.column_dimensions[get_column_letter(i)].width=w
 for row in ws.iter_rows(min_row=2):
  for c in row:c.alignment=Alignment(vertical='top',wrap_text=True)
 x.save(out); print(f'Saved {out} and {out.with_suffix(".json")}',flush=True)
if __name__=='__main__': main()
