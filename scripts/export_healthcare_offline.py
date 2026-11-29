"""Export Healthcare scoring inputs/results for offline local processing and later Neon import."""
import csv
import json
from datetime import date, datetime
from pathlib import Path

import psycopg

from cis_fin.postgres import secure_postgres_dsn
from cis_fin.settings import Settings


def json_value(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.hex()
    return value


def export_table(cursor, output, filename, query, params=()):
    cursor.execute(query.replace("%", "%%"), params)
    columns = [item.name for item in cursor.description]
    path = output / filename
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in cursor.fetchall():
            writer.writerow({column: json_value(value) for column, value in zip(columns, row)})
    return path, sum(1 for _ in path.open("r", encoding="utf-8")) - 1


def main():
    output = Path("artifacts/healthcare_offline_export")
    output.mkdir(parents=True, exist_ok=True)
    settings = Settings.from_env()
    counts = {}
    with psycopg.connect(secure_postgres_dsn(settings.database_url), connect_timeout=15) as connection:
        with connection.cursor() as cursor:
            tables = [
                ("companies.csv", "SELECT company_id, symbol, company_name, sector, industry FROM companies WHERE lower(coalesce(industry,'')) LIKE '%health%' OR lower(coalesce(industry,'')) LIKE '%pharma%'"),
                ("documents.csv", "SELECT d.document_id, d.company_id, d.document_title, d.fiscal_year, d.processing_status, d.checksum FROM documents d JOIN companies c ON c.company_id=d.company_id WHERE lower(coalesce(c.industry,'')) LIKE '%health%' OR lower(coalesce(c.industry,'')) LIKE '%pharma%'"),
                ("chunks.csv", "SELECT ch.chunk_id, ch.document_id, ch.company_id, ch.chunk_index, ch.page_start, ch.page_end, ch.chunk_text FROM chunks ch JOIN companies c ON c.company_id=ch.company_id WHERE lower(coalesce(c.industry,'')) LIKE '%health%' OR lower(coalesce(c.industry,'')) LIKE '%pharma%'"),
                ("healthcare_questions.csv", "SELECT question_id, question_key, construct, toe_dimension, question_text, source FROM healthcare_custom_questions ORDER BY question_key"),
                ("healthcare_evidence.csv", "SELECT e.question_id, e.chunk_id, e.match_count, e.ai_score, e.ai_confidence, e.ai_rationale, e.evidence_quote FROM healthcare_custom_question_evidence e JOIN chunks ch ON ch.chunk_id=e.chunk_id JOIN companies c ON c.company_id=ch.company_id WHERE lower(coalesce(c.industry,'')) LIKE '%health%' OR lower(coalesce(c.industry,'')) LIKE '%pharma%'"),
            ]
            for filename, query in tables:
                _, count = export_table(cursor, output, filename, query)
                counts[filename] = count
    manifest = {
        "format": "cis-fin-healthcare-offline-v1",
        "source": "Neon PostgreSQL",
        "files": counts,
        "preserve_ids": ["company_id", "document_id", "chunk_id", "question_id"],
        "import_order": ["companies.csv", "documents.csv", "chunks.csv", "healthcare_questions.csv", "healthcare_evidence.csv"],
        "notes": "Run local scoring against chunks.csv. Import healthcare_evidence.csv after scoring; do not regenerate IDs.",
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "files": counts}, indent=2))


if __name__ == "__main__":
    main()
