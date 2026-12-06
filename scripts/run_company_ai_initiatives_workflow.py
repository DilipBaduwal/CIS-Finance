"""Review every company chunk with strict and lenient AI-initiative passes."""
import argparse, json, re, sys, time
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from urllib.request import Request, urlopen
import psycopg
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from cis_fin.postgres import secure_postgres_dsn
from cis_fin.settings import Settings
from extract_company_ai_initiatives import RETRIEVAL_TERMS

SCHEMA = {"type":"object","properties":{
 "initiatives":{"type":"array","items":{"type":"object","properties":{
  "topic":{"type":"string"},"initiative":{"type":"string"},"activity":{"type":"string"},"stage":{"type":"string"},
  "evidence_quote":{"type":"string"},"score":{"type":"integer","minimum":0,"maximum":5},
  "confidence":{"type":"number","minimum":0,"maximum":1},"rationale":{"type":"string"}},
  "required":["topic","initiative","activity","stage","evidence_quote","score","confidence","rationale"]}},
 "abstention_reason":{"type":"string"}},"required":["initiatives","abstention_reason"]}

BASE = """Review this annual-report chunk for company AI-related initiatives. Return JSON only.
Identify company initiatives that are doing, implementing, operating, piloting, funding,
researching, or training people for AI. Include clinical AI, operational AI, analytics,
AI-enabled digital workflows, data/AI platforms, AI cybersecurity, AI partnerships,
AI research, and employee or healthcare-professional AI training. Do not infer an
initiative from generic innovation language. Every evidence_quote must be copied
verbatim from the chunk. The topic must be a concise report-style heading. Stage must
be implemented, ongoing, pilot, planned, research, training, or unclear. Score 5 for
an explicit implemented company initiative, 4 for an explicit initiative with limited
detail, 3 for explicit pilot/planned/research/training activity, 2 for credible AI
enabling activity, 1 for a vague relevant mention, and 0 for none.
"""
MODES = {
 'strict': "Use a strict threshold: reject generic technology, aspirations, industry trends, and unsupported inference. Require clear company action and a clear AI connection.",
 'lenient': "Use a moderately broad threshold: include explicit AI-enabling data platforms, digital workflows, cybersecurity, analytics, pilots, planned deployments, and AI or technology training when materially connected to the company, while rejecting completely generic innovation language."
}
SYNTHESIS_SCHEMA={"type":"object","properties":{
 "final_status":{"type":"string","enum":["implemented","ongoing","pilot","planned","research","training","supporting_only","unclear"]},
 "final_score":{"type":"integer","minimum":0,"maximum":5},"confidence":{"type":"number","minimum":0,"maximum":1},
 "rationale":{"type":"string"},"implementation_pages":{"type":"array","items":{"type":"string"}}},
 "required":["final_status","final_score","confidence","rationale","implementation_pages"]}

def ask(settings, text, mode):
 body={"model":settings.ollama_model,"stream":False,"think":False,"format":SCHEMA,
       "options":{"temperature":0,"num_predict":900},"messages":[{"role":"user","content":BASE+'\n'+MODES[mode]+'\nCHUNK:\n'+text[:10000]}]}
 req=Request(settings.ollama_base_url.rstrip('/')+'/api/chat',data=json.dumps(body).encode(),headers={'Content-Type':'application/json'},method='POST')
 with urlopen(req,timeout=600) as res: payload=json.loads(res.read())
 content=(payload.get('message',{}).get('content') or '').strip()
 if not content: raise ValueError('empty Ollama response')
 try: result=json.loads(content)
 except json.JSONDecodeError:
  a,b=content.find('{'),content.rfind('}')
  if a<0 or b<=a: raise ValueError('no JSON in Ollama response')
  result=json.loads(content[a:b+1])
 for item in result.get('initiatives',[]):
  if item.get('evidence_quote') and item['evidence_quote'] not in text: raise ValueError('non-verbatim evidence quote')
 return result

def similar(a,b):
 a=re.sub(r'[^a-z0-9 ]','',a.lower()).strip(); b=re.sub(r'[^a-z0-9 ]','',b.lower()).strip()
 families=[
  {'ai','training','education','talent','skills','skill','workforce','professionals','upskilling'},
  {'feedback','analyser','analyzer','complaints','patient'},
  {'symptom','search'}, {'preopd','assessment','preconsultation'},
  {'icd','coding','medical','coding'}, {'journey','liver','transplant'},
  {'ehr','emr','electronic','record'}, {'cybersecurity','cyber','privacy','security'},
  {'chatbot','conversational','assistant'}, {'radiomics','computer','vision','imaging'},
 ]
 at=set(a.split()); bt=set(b.split())
 for family in families:
  if len(at & family) >= 2 and len(bt & family) >= 2: return True
 return a==b or a in b or b in a or SequenceMatcher(None,a,b).ratio() >= .86

def synthesize(settings, topic, group):
 evidence=[]
 for x in group:
  evidence.append("MODE={} | pages={}-{} | score={} | stage={} | initiative={} | quote={} | rationale={}".format(
   x.get('mode'),x.get('page_start'),x.get('page_end'),x.get('score'),x.get('stage'),x.get('initiative'),x.get('evidence_quote'),x.get('rationale')))
 prompt="""Synthesize the evidence for one AI initiative topic. Return JSON only.
Do not rescore or erase the individual chunk scores. Decide the topic-level status
from the strongest direct evidence. A direct implemented company action can make
the final topic status implemented even if other chunks are only supporting. The
final score is the strength of the topic as a whole: 5 explicit implemented action,
4 explicit action with limited detail, 3 pilot/planned/research/training, 2 only
supporting AI-enabling evidence, 1 vague mention, 0 unsupported. List only pages
that directly support implementation in implementation_pages. Do not invent facts.

TOPIC: """+topic+"\nEVIDENCE:\n"+"\n".join(evidence)
 body={"model":settings.ollama_model,"stream":False,"think":False,"format":SYNTHESIS_SCHEMA,"options":{"temperature":0,"num_predict":500},"messages":[{"role":"user","content":prompt}]}
 req=Request(settings.ollama_base_url.rstrip('/')+'/api/chat',data=json.dumps(body).encode(),headers={'Content-Type':'application/json'},method='POST')
 with urlopen(req,timeout=600) as res: payload=json.loads(res.read())
 content=(payload.get('message',{}).get('content') or '').strip(); a,b=content.find('{'),content.rfind('}')
 if a<0 or b<=a: raise ValueError('no synthesis JSON')
 return json.loads(content[a:b+1])

def main():
 p=argparse.ArgumentParser(); p.add_argument('--company-id',required=True); p.add_argument('--company-name',default='company'); p.add_argument('--output',required=True); p.add_argument('--rag-filter',action='store_true'); args=p.parse_args()
 settings=Settings.from_env()
 try:
  with urlopen(settings.ollama_base_url.rstrip('/')+'/api/tags',timeout=5) as health:
   if health.status != 200: raise RuntimeError(f'Ollama health check returned HTTP {health.status}')
 except Exception as exc:
  raise SystemExit(f'Ollama is not reachable at {settings.ollama_base_url}: {exc}')
 dsn=secure_postgres_dsn(settings.database_url)
 with psycopg.connect(dsn,connect_timeout=15) as con:
  with con.cursor() as cur:
   cur.execute("""CREATE TABLE IF NOT EXISTS company_ai_initiative_stage1 (
     result_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), company_id uuid NOT NULL,
     company_name text NOT NULL, model text NOT NULL, review_mode text NOT NULL CHECK (review_mode IN ('strict','lenient')),
     chunk_id uuid NOT NULL, page_start integer, page_end integer, chunk_index integer NOT NULL,
     topic text, initiative text, activity text, stage text, score integer, confidence numeric,
     evidence_quote text, rationale text, abstention_reason text, chunk_text text NOT NULL,
     started_at_utc timestamptz NOT NULL, ended_at_utc timestamptz NOT NULL, elapsed_seconds numeric NOT NULL,
     created_at timestamptz NOT NULL DEFAULT now()
   )""")
   cur.execute("""CREATE TABLE IF NOT EXISTS company_ai_initiative_stage2 (
     topic_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), company_id uuid NOT NULL,
     company_name text NOT NULL, model text NOT NULL, topic text NOT NULL,
     final_status text NOT NULL, final_score integer, confidence numeric,
     final_rationale text, implementation_pages text[], created_at timestamptz NOT NULL DEFAULT now()
   )""")
   cur.execute("DELETE FROM company_ai_initiative_stage1 WHERE company_id=%s AND model=%s",(args.company_id,settings.ollama_model))
   cur.execute("DELETE FROM company_ai_initiative_stage2 WHERE company_id=%s AND model=%s",(args.company_id,settings.ollama_model))
   con.commit()
   cur.execute("SELECT chunk_id::text,page_start,page_end,chunk_index,chunk_text FROM chunks WHERE company_id=%s ORDER BY chunk_index,page_start,chunk_id",(args.company_id,))
   chunks=cur.fetchall()
 if not chunks: raise SystemExit('No chunks found')
 total_chunks=len(chunks)
 if args.rag_filter:
  chunks=[row for row in chunks if RETRIEVAL_TERMS.search(row[4] or '')]
  print(f'Expanded RAG candidates: {len(chunks)}/{total_chunks}',flush=True)
 print(f'{args.company_name}: {len(chunks)} chunks; strict + lenient; model={settings.ollama_model}',flush=True)
 records=[]
 for n,(cid,ps,pe,ci,text) in enumerate(chunks,1):
  for mode in ('strict','lenient'):
   started=datetime.now(timezone.utc); tick=time.perf_counter()
   try: result=ask(settings,text,mode)
   except Exception as exc: result={'initiatives':[],'abstention_reason':f'{type(exc).__name__}: {exc}'}
   ended=datetime.now(timezone.utc); elapsed=round(time.perf_counter()-tick,3)
   items=result.get('initiatives',[]) or [{}]
   with psycopg.connect(dsn,connect_timeout=15) as db:
    with db.cursor() as cur:
     for item in items:
      cur.execute("""INSERT INTO company_ai_initiative_stage1
       (company_id,company_name,model,review_mode,chunk_id,page_start,page_end,chunk_index,topic,initiative,activity,stage,score,confidence,evidence_quote,rationale,abstention_reason,chunk_text,started_at_utc,ended_at_utc,elapsed_seconds)
       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
       (args.company_id,args.company_name,settings.ollama_model,mode,cid,ps,pe,ci,item.get('topic'),item.get('initiative'),item.get('activity'),item.get('stage'),item.get('score'),item.get('confidence'),item.get('evidence_quote'),item.get('rationale'),result.get('abstention_reason',''),text,started,ended,elapsed))
    db.commit()
   for item in result.get('initiatives',[]): records.append({**item,'mode':mode,'chunk_id':cid,'page_start':ps,'page_end':pe,'chunk_index':ci,'chunk_text':text,'elapsed_seconds':elapsed})
  print(f'[{n}/{len(chunks)}] chunks reviewed; initiatives={len(records)}',flush=True)
 groups=[]
 for item in records:
  group=next((g for g in groups if similar(item.get('topic',''),g[0].get('topic',''))),None)
  if group is None: groups.append([item])
  else: group.append(item)
 print(f'Stage 2: {len(records)} raw initiative records merged into {len(groups)} topics',flush=True)
 wb=Workbook(); stage1=wb.active; stage1.title='Stage 1 - chunk scores'
 stage1.append(['Company','Model','Review mode','Chunk ID','Pages','Chunk index','Topic','Initiative','Activity','Stage','Score','Confidence','Evidence','Rationale','Elapsed seconds','Source chunk'])
 for x in records:
  stage1.append([args.company_name,settings.ollama_model,x['mode'],x['chunk_id'],f"{x['page_start']}-{x['page_end']}",x['chunk_index'],x.get('topic'),x.get('initiative'),x.get('activity'),x.get('stage'),x.get('score'),x.get('confidence'),x.get('evidence_quote'),x.get('rationale'),x.get('elapsed_seconds'),' '+x['chunk_text']])
 ws=wb.create_sheet('Stage 2 - topic scores')
 ws.append(['Topic ID','Topic','Final status','Final score','Final confidence','Final topic rationale','Implementation pages','Initiatives','Activities','Stages','Individual model results','Evidence','AI rationale','Chunk IDs','Page ranges','Chunk indexes','Source chunks'])
 for topic_num, group in enumerate(groups,1):
  def unique(field):
   out=[]
   for x in group:
    value=str(x.get(field,'') or '')
    if value and value not in out: out.append(value)
   return '\n'.join(out)
  scores=[x['score'] for x in group if isinstance(x.get('score'),int)]
  topic=group[0].get('topic','')
  print(f'Stage 2 topic [{topic_num}/{len(groups)}] synthesizing: {topic}',flush=True)
  try: summary=synthesize(settings,topic,group)
  except Exception as exc: summary={'final_status':'unclear','final_score':max(scores) if scores else 0,'confidence':0,'rationale':f'Synthesis failed: {type(exc).__name__}: {exc}','implementation_pages':[]}
  import uuid
  topic_id=str(uuid.uuid4())
  with psycopg.connect(dsn,connect_timeout=15) as db:
   with db.cursor() as cur:
    cur.execute("""INSERT INTO company_ai_initiative_stage2
      (topic_id,company_id,company_name,model,topic,final_status,final_score,confidence,final_rationale,implementation_pages)
      VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",(topic_id,args.company_id,args.company_name,settings.ollama_model,topic,summary.get('final_status'),summary.get('final_score'),summary.get('confidence'),summary.get('rationale'),summary.get('implementation_pages',[])))
   db.commit()
  ws.append([topic_id,topic,summary.get('final_status'),summary.get('final_score'),summary.get('confidence'),summary.get('rationale'),'\n'.join(summary.get('implementation_pages',[])),unique('initiative'),unique('activity'),unique('stage'),
   '\n'.join(f"{x['mode']}: score={x.get('score')} confidence={x.get('confidence')}" for x in group),
   '\n'.join(f"[{x['mode']}] {x.get('evidence_quote','')}" for x in group if x.get('evidence_quote')),
   '\n'.join(f"[{x['mode']}] {x.get('rationale','')}" for x in group if x.get('rationale')),
   '\n'.join(dict.fromkeys(x['chunk_id'] for x in group)), '\n'.join(f"{x['page_start']}-{x['page_end']}" for x in group),
   '\n'.join(str(x['chunk_index']) for x in group), '\n\n--- SOURCE CHUNK ---\n\n'.join(dict.fromkeys(x['chunk_text'] for x in group))])
 for sheet in (stage1,ws):
  for cell in sheet[1]: cell.font=Font(bold=True,color='FFFFFF'); cell.fill=PatternFill('solid',fgColor='1F4E78'); cell.alignment=Alignment(wrap_text=True)
  sheet.freeze_panes='A2'; sheet.auto_filter.ref=sheet.dimensions
 for i,width in enumerate([36,18,14,42,18,14,48,60,55,18,12,18,85,85,18,110],1): stage1.column_dimensions[get_column_letter(i)].width=width
 for i,width in enumerate([38,48,18,12,18,85,22,60,55,18,35,85,85,42,24,18,110],1): ws.column_dimensions[get_column_letter(i)].width=width
 for row in stage1.iter_rows(min_row=2):
  for c in row:c.alignment=Alignment(vertical='top',wrap_text=True)
 for row in ws.iter_rows(min_row=2):
  for cell in row: cell.alignment=Alignment(vertical='top',wrap_text=True)
 out=ROOT/args.output; out.parent.mkdir(parents=True,exist_ok=True); wb.save(out); print(f'Saved {out} ({len(groups)} merged topics)',flush=True)

if __name__=='__main__': main()
