"""Retrieve and score a local JSON question set for selected Healthcare companies."""
import argparse
import json
import sys
from pathlib import Path
from uuid import UUID

import psycopg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from cis_fin.postgres import secure_postgres_dsn
from cis_fin.settings import Settings
from cis_fin.vector_index import OllamaEmbedder, QdrantRestClient
from score_healthcare_custom_chunks import score_passages_with_retry


def load_question_set(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    questions = data.get("questions", [])
    if data.get("question_set_id") != "sample1_test":
        raise ValueError("This workflow expects question_set_id=sample1_test.")
    if len(questions) != 30:
        raise ValueError("sample1_test must contain exactly 30 questions.")
    return data, questions


def ensure_tables(cursor):
    cursor.execute("""CREATE TABLE IF NOT EXISTS healthcare_question_sets (
        question_set_id text PRIMARY KEY, name text NOT NULL, industry text NOT NULL,
        question_count integer NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now()
    )""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS healthcare_question_set_questions (
        question_set_id text NOT NULL REFERENCES healthcare_question_sets(question_set_id) ON DELETE CASCADE,
        question_key text NOT NULL, question_text text NOT NULL,
        PRIMARY KEY (question_set_id, question_key)
    )""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS healthcare_question_set_evidence (
        question_set_id text NOT NULL, question_key text NOT NULL,
        company_id uuid NOT NULL REFERENCES companies(company_id) ON DELETE CASCADE,
        chunk_id uuid NOT NULL REFERENCES chunks(chunk_id) ON DELETE CASCADE,
        match_count integer NOT NULL, ai_score integer CHECK (ai_score IS NULL OR ai_score BETWEEN 0 AND 5),
        ai_confidence numeric, ai_rationale text NOT NULL DEFAULT '', evidence_quote text NOT NULL DEFAULT '',
        PRIMARY KEY (question_set_id, question_key, company_id, chunk_id),
        FOREIGN KEY (question_set_id, question_key)
          REFERENCES healthcare_question_set_questions(question_set_id, question_key) ON DELETE CASCADE
    )""")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--question-set", required=True)
    parser.add_argument("--company-id", action="append", required=True)
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    settings = Settings.from_env()
    question_set, questions = load_question_set(args.question_set)
    company_ids = [str(UUID(value)) for value in args.company_id]
    embedder = OllamaEmbedder(settings.ollama_base_url, settings.ollama_embedding_model)
    qdrant = QdrantRestClient(settings.qdrant_url, settings.qdrant_api_key, timeout_seconds=60)

    with psycopg.connect(secure_postgres_dsn(settings.database_url), connect_timeout=15) as connection:
        with connection.cursor() as cursor:
            ensure_tables(cursor)
            cursor.execute("""INSERT INTO healthcare_question_sets(question_set_id,name,industry,question_count)
                VALUES (%s,%s,%s,%s) ON CONFLICT(question_set_id) DO UPDATE SET name=EXCLUDED.name,
                industry=EXCLUDED.industry, question_count=EXCLUDED.question_count, updated_at=now()""",
                (question_set["question_set_id"], question_set["name"], question_set["industry"], len(questions)))
            for item in questions:
                cursor.execute("""INSERT INTO healthcare_question_set_questions(question_set_id,question_key,question_text)
                    VALUES (%s,%s,%s) ON CONFLICT(question_set_id,question_key) DO UPDATE SET question_text=EXCLUDED.question_text""",
                    (question_set["question_set_id"], item["question_id"], item["question"]))
            connection.commit()

            for company_number, company_id in enumerate(company_ids, 1):
                cursor.execute("SELECT company_name FROM companies WHERE company_id=%s AND lower(industry)='healthcare'", (company_id,))
                company = cursor.fetchone()
                if not company:
                    raise RuntimeError("Company is not classified as Healthcare: {}".format(company_id))
                cursor.execute("SELECT chunk_id::text, document_id::text FROM chunks WHERE company_id=%s", (company_id,))
                chunks = cursor.fetchall()
                if not chunks:
                    raise RuntimeError("No chunks found for {}".format(company[0]))
                chunk_ids = {row[0] for row in chunks}
                document_ids = sorted({row[1] for row in chunks})
                print("Company {}/{}: {} ({} chunks)".format(company_number, len(company_ids), company[0], len(chunk_ids)), flush=True)

                for index, item in enumerate(questions, 1):
                    key, question = item["question_id"], item["question"]
                    cursor.execute("SELECT count(*) FROM healthcare_question_set_evidence WHERE question_set_id=%s AND question_key=%s AND company_id=%s", (question_set["question_set_id"], key, company_id))
                    already = cursor.fetchone()[0]
                    if args.resume and already:
                        print("Question {}/{} {}: resumed".format(index, len(questions), key), flush=True)
                        continue
                    vector = embedder.embed([question])[0]
                    result = qdrant._request("POST", "/collections/{}/points/query".format(settings.qdrant_collection), {
                        "query": vector, "filter": {"must": [{"key": "document_id", "match": {"any": document_ids}}]},
                        "params": {"exact": True}, "limit": args.top_k, "with_payload": ["chunk_id"], "with_vector": False,
                    })
                    candidates = []
                    for point in result.get("result", {}).get("points", []):
                        chunk_id = str(point.get("payload", {}).get("chunk_id", ""))
                        if chunk_id in chunk_ids:
                            candidates.append((round(float(point.get("score", 0)) * 1000), chunk_id))
                    candidates = sorted(candidates, reverse=True)[:args.top_k]
                    cursor.execute("DELETE FROM healthcare_question_set_evidence WHERE question_set_id=%s AND question_key=%s AND company_id=%s", (question_set["question_set_id"], key, company_id))
                    if candidates:
                        cursor.executemany("""INSERT INTO healthcare_question_set_evidence
                            (question_set_id,question_key,company_id,chunk_id,match_count)
                            VALUES (%s,%s,%s,%s,%s)""", [(question_set["question_set_id"], key, company_id, cid, score) for score, cid in candidates])
                        cursor.execute("SELECT chunk_id::text, chunk_text FROM chunks WHERE chunk_id = ANY(%s::uuid[])", ([cid for _, cid in candidates],))
                        texts = {cid: text for cid, text in cursor.fetchall()}
                        verdicts = score_passages_with_retry(settings, question, [texts[cid] for _, cid in candidates])
                        for (_, chunk_id), verdict in zip(candidates, verdicts, strict=True):
                            relevant = bool(verdict.get("relevant"))
                            score = int(verdict["score"]) if relevant else None
                            quote = verdict.get("evidence_quote", "") if relevant else ""
                            rationale = verdict.get("rationale", "") if relevant else ""
                            cursor.execute("""UPDATE healthcare_question_set_evidence SET ai_score=%s,ai_confidence=%s,ai_rationale=%s,evidence_quote=%s
                                WHERE question_set_id=%s AND question_key=%s AND company_id=%s AND chunk_id=%s""",
                                (score, float(verdict.get("confidence", 0)), rationale, quote, question_set["question_set_id"], key, company_id, chunk_id))
                    connection.commit()
                    print("Question {}/{} {}: {} candidates".format(index, len(questions), key, len(candidates)), flush=True)
    print("sample1_test scoring complete.", flush=True)


if __name__ == "__main__":
    main()
