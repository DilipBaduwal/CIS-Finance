"""Streamlit landing page for configuration and read-only service checks."""

import hashlib
import tempfile
import uuid
import json
import os
import re
import subprocess
import sys
from collections import deque
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

# Researcher ingestion and local inference are intentionally CPU-only. This
# prevents Docling/Ollama workloads from competing for the small workstation GPU.
os.environ.setdefault("CUDA_VISIBLE_DEVICES", "-1")

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

import streamlit as st


def export_postgres_json(current_settings):
    """Create a read-only JSON export of the public PostgreSQL schema."""
    import psycopg
    from cis_fin.postgres import secure_postgres_dsn

    if not current_settings.database_url:
        raise ValueError("DATABASE_URL is not configured.")
    with psycopg.connect(secure_postgres_dsn(current_settings.database_url), connect_timeout=20) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT table_name
                   FROM information_schema.tables
                   WHERE table_schema='public' AND table_type='BASE TABLE'
                   ORDER BY table_name"""
            )
            table_names = [row[0] for row in cursor.fetchall()]
            tables = {}
            for table_name in table_names:
                cursor.execute('SELECT * FROM "{}"'.format(table_name.replace('"', '""')))
                columns = [description.name for description in cursor.description]
                tables[table_name] = {
                    "columns": columns,
                    "rows": [dict(zip(columns, row)) for row in cursor.fetchall()],
                }
    return {
        "format": "cis-fin-postgresql-json-v1",
        "exported_at_utc": datetime.now(timezone.utc).isoformat(),
        "tables": tables,
    }


def record_chunked_upload(current_settings, document_id, checksum, filename, company_id, requested_start, requested_end, duplicate=False):
    """Maintain a local audit register for chunked files and their page windows."""
    import psycopg
    from cis_fin.postgres import secure_postgres_dsn

    with psycopg.connect(secure_postgres_dsn(current_settings.database_url), connect_timeout=15) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT d.selected_page_start, d.selected_page_end, COUNT(*)
                     FROM chunks ch JOIN documents d ON d.document_id=ch.document_id
                    WHERE ch.document_id=%s GROUP BY d.selected_page_start, d.selected_page_end""",
                (document_id,),
            )
            row = cursor.fetchone()
            if row:
                page_start, page_end, chunk_count = row
            else:
                page_start, page_end, chunk_count = requested_start, requested_end, 0
    register_path = Path("artifacts/chunked_files.json")
    register_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        records = json.loads(register_path.read_text(encoding="utf-8")) if register_path.exists() else []
    except (OSError, ValueError):
        records = []
    record = {
        "filename": filename,
        "checksum": checksum,
        "company_id": str(company_id),
        "document_id": str(document_id),
        "page_start": page_start,
        "page_end": page_end,
        "chunk_count": chunk_count,
        "duplicate_upload": duplicate,
        "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    existing = next((item for item in records if item.get("checksum") == checksum and item.get("company_id") == str(company_id)), None)
    if existing:
        existing.update(record)
    else:
        records.append(record)
    register_path.write_text(json.dumps(records, indent=2), encoding="utf-8")
    return page_start, page_end, chunk_count

from cis_fin.company_queries import (
    CompanyLookupError,
    export_document_chunks,
    list_recent_documents,
)
from cis_fin.companies import register_detected_company
from cis_fin.connectivity import check_database, check_qdrant, check_storage
from cis_fin.extraction import (
    ExtractionError,
    available_extractors,
    extract_opening_pages_with_fallback,
    pdf_page_count,
    stream_pdf_pages,
)
from cis_fin.page_index import detect_header_entries, detect_index_entries, map_printed_pages_to_pdf, merge_page_ranges
from cis_fin.ingestion import (
    DocumentRequest,
    IngestionError,
    PostgresIngestionStore,
    ingest_pdf,
    resume_extraction_job,
)
from cis_fin.migrations import MigrationError, run_migrations
from cis_fin.pipeline import (
    PipelineProcessingError,
    cancel_document_job,
    get_document_progress,
    process_document_pipeline,
    retry_failed_document_job,
    reset_zero_candidate_job,
    resume_paused_document_job,
)
from cis_fin.auth import authenticate, configured_users
from cis_fin.question_review import QuestionReviewError, edit_question_candidate
from cis_fin.report_metadata import (
    ReportMetadataError,
    extract_basic_report_metadata,
    extract_basic_workbook_metadata,
    suggest_report_metadata,
    suggest_workbook_metadata,
)
from cis_fin.nifty_lookup import (
    NiftyLookupError,
    find_master_equity_hint,
    find_master_equity_in_text,
    lookup_master_equity,
    lookup_local_nifty500,
)
from cis_fin.settings import Settings
from cis_fin.storage import ObjectStoreError, S3ObjectStore


st.set_page_config(page_title="CIS-FIN Research Pipeline", page_icon="📚", layout="wide")

st.markdown(
    """
    <style>
    .block-container { max-width: 1850px; padding-top: 2rem; padding-bottom: 4rem; }
    [data-testid="stSidebar"] { border-right: 1px solid rgba(128,128,128,.18); }
    [data-testid="stMetric"] { background: rgba(127,127,127,.08); border: 1px solid rgba(128,128,128,.16); padding: 14px; border-radius: 12px; }
    div[data-testid="stStatusWidget"] { border-radius: 12px; }
    .hero { padding: 1.8rem 2rem; border-radius: 20px; background: linear-gradient(135deg,#172554 0%,#0f766e 100%); color: white; margin-bottom: 1.2rem; box-shadow: 0 12px 30px rgba(15,118,110,.18); }
    .hero h1 { margin: 0; font-size: 2.45rem; }
    .hero p { margin: .35rem 0 0; opacity: .86; }
    .section-label { color: #64748b; font-size: .75rem; text-transform: uppercase; letter-spacing: .14em; font-weight: 800; margin: 1.5rem 0 .45rem; }
    div[data-testid="stFileUploader"] { border: 2px dashed rgba(20,184,166,.55); border-radius: 16px; padding: .5rem; background: rgba(20,184,166,.04); }
    div[data-testid="stForm"] { border-radius: 16px; padding: 1.2rem; border: 1px solid rgba(128,128,128,.22); }
    .step-card { border-left: 4px solid #14b8a6; padding: .25rem 0 .25rem 1rem; margin: 1rem 0; }
    </style>
    """,
    unsafe_allow_html=True,
)

if "authenticated_user" not in st.session_state:
    st.markdown(
        '<div class="hero"><h1>📚 CIS-FIN</h1><p>Evidence-grounded financial research, in one calm workspace.</p></div>',
        unsafe_allow_html=True,
    )
    _, login_column, _ = st.columns([1, 1.2, 1])
    with login_column:
        st.subheader("Welcome back")
        st.caption("Sign in to upload reports and continue your research work.")
        with st.form("login_form"):
            login_username = st.text_input("Username", placeholder="Enter your username")
            login_password = st.text_input("Password", type="password", placeholder="Enter your password")
            login_submitted = st.form_submit_button("Sign in", use_container_width=True)
    if login_submitted:
        if authenticate(login_username, login_password):
            st.session_state["authenticated_user"] = login_username.strip()
            st.rerun()
        st.error("Invalid username or password.")
    if not configured_users():
        st.warning("No users are configured. Set CIS_FIN_USER_1_USERNAME/PASSWORD through CIS_FIN_USER_5_USERNAME/PASSWORD.")
    st.stop()


def run_pipeline_with_ui_progress(current_settings, job_id, status_container):
    question_bar = st.progress(0, text="Question generation: waiting for the first chunk…")

    def report(message):
        if message.startswith("QUESTION_PROGRESS|"):
            _, completed_text, total_text = message.split("|", 2)
            completed, total = int(completed_text), int(total_text)
            if total:
                question_bar.progress(
                    min(completed / total, 1.0),
                    text="Question generation: {} / {} chunks checkpointed".format(completed, total),
                )
            status_container.update(label="Generating grounded questions…", state="running")
        else:
            status_container.update(label=message, state="running")

    return process_document_pipeline(current_settings, job_id, progress_callback=report)



def run_healthcare_scoring_with_ui_progress(company_id):
    root = Path(__file__).resolve().parent
    command = [
        sys.executable, "-u", str(root / "scripts" / "score_healthcare_company.py"),
        "--company-id", str(company_id),
    ]
    environment = dict(os.environ, PYTHONPATH=str(root / "src"))
    with st.status("Running Healthcare 46-question evidence scoring…", expanded=True) as status:
        retrieval = st.progress(0, text="Searching the company's indexed passages…")
        review = st.empty()
        details = st.empty()
        recent_output = deque(maxlen=20)
        scored_questions = set()
        scored_pairs = irrelevant_pairs = 0
        with subprocess.Popen(
            command, cwd=root, env=environment, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, bufsize=1,
        ) as scoring:
            for raw_line in scoring.stdout:
                line = raw_line.strip()
                recent_output.append(raw_line)
                match = re.fullmatch(r"Retrieved (\d+)/(\d+) (.+): (\d+) candidates", line)
                if match:
                    completed, total, question, candidates = match.groups()
                    retrieval.progress(
                        int(completed) / int(total),
                        text=f"Evidence search · {completed}/{total} questions · {question}: {candidates} passages",
                    )
                    continue
                match = re.fullmatch(r"Reviewed (\d+)/(\d+) (.+): (irrelevant|[0-5]/5)", line)
                if match:
                    completed, total, question, outcome = match.groups()
                    if outcome == "irrelevant":
                        irrelevant_pairs += 1
                    else:
                        scored_pairs += 1
                        scored_questions.add(question)
                    review.progress(int(completed) / int(total), text=f"Reviewed {completed}/{total} question–passage pairs")
                    details.write(
                        f"{scored_pairs} scored · {irrelevant_pairs} irrelevant · "
                        f"{len(scored_questions)}/46 questions with a score"
                    )
            if scoring.wait() != 0:
                status.update(label="Healthcare scoring failed", state="error")
                st.error("".join(recent_output)[-2000:] or "Healthcare scoring failed without an error message.")
                return
        status.update(label="Healthcare 46-question scoring complete", state="complete")
        if not scored_pairs and not irrelevant_pairs:
            details.write("No passages were retrieved for scoring.")


def render_sample1_test_page(current_settings):
    """Score selected companies against sample1_test using the local CSV export."""
    import csv
    import hashlib
    import pandas as pd

    export = Path(__file__).resolve().parent / "artifacts" / "healthcare_offline_export"
    companies_path = export / "companies.csv"
    results_dir = Path(__file__).resolve().parent / "artifacts" / "healthcare_offline_results"
    st.markdown('<div class="hero"><h1>Healthcare · sample1_test</h1><p>Local LLM quality testing against saved Healthcare chunks.</p></div>', unsafe_allow_html=True)
    st.info("Offline mode: Neon is not used. Existing local chunks are reused, and no documents are re-uploaded or re-chunked.")
    if not companies_path.exists():
        st.error("Local export is missing: {}".format(companies_path))
        return
    with companies_path.open(encoding="utf-8", newline="") as handle:
        local_companies = list(csv.DictReader(handle))
    local_companies = [row for row in local_companies if "health" in row.get("industry", "").lower() or "pharma" in row.get("industry", "").lower()]
    question_file = Path(__file__).resolve().parent / "artifacts" / "sample1_test_150.txt"
    question_lines = [line.strip() for line in question_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    question_set = {
        "question_set_id": "sample1_test_150",
        "questions": [
            {"question_id": "q{:03d}".format(int(line.split(".", 1)[0])), "question": line.split(".", 1)[1].strip()}
            for line in question_lines if "." in line and line.split(".", 1)[0].isdigit()
        ],
    }
    current_questions = {
        item["question_id"]: hashlib.sha256(item["question"].strip().encode("utf-8")).hexdigest()
        for item in question_set.get("questions", [])
    }
    current_question_count = len(current_questions)
    model_options = ["qwen3.5:9b", "gpt-oss:20b"]
    selected_model = st.selectbox(
        "Scoring model",
        model_options,
        index=model_options.index(current_settings.ollama_model) if current_settings.ollama_model in model_options else 0,
        key="sample1_model",
        help="Completion and results are tracked separately for each model.",
    )
    model_slug = selected_model.replace(":", "_")
    model_results_path = results_dir / "sample1_test_150_results_{}.json".format(model_slug)
    legacy_qwen_path = results_dir / "sample1_test_150_results.json"
    results_path = model_results_path if model_results_path.exists() or selected_model != "qwen3.5:9b" else legacy_qwen_path
    fresh_run = st.checkbox(
        "Start a fresh run for this model",
        value=False,
        key="sample1_fresh_run",
        help="Ignore saved results for the selected model and score all 30 questions again.",
    )
    completed_question_ids = {}
    if results_path.exists() and not fresh_run:
        for result in json.loads(results_path.read_text(encoding="utf-8")):
            completed_question_ids.setdefault(result["company_id"], set()).add((result["question_id"], result.get("question_hash", "")))
    chunks_path = export / "chunks.csv"
    chunk_counts = {}
    if chunks_path.exists():
        with chunks_path.open(encoding="utf-8", newline="") as handle:
            for chunk in csv.DictReader(handle):
                chunk_counts[chunk["company_id"]] = chunk_counts.get(chunk["company_id"], 0) + 1
    current_question_keys = set(current_questions.items())
    incomplete_companies = [row for row in local_companies if not current_question_keys.issubset(completed_question_ids.get(row["company_id"], set()))]
    complete_companies = [row for row in local_companies if current_question_keys.issubset(completed_question_ids.get(row["company_id"], set()))]
    labels = {
        "{} · {} · {} chunks".format(row["company_name"], row["symbol"], chunk_counts.get(row["company_id"], 0)): row["company_id"]
        for row in incomplete_companies
    }
    st.caption("Current question set: {} questions. Completion is tracked independently for {}.".format(current_question_count, selected_model))
    if complete_companies:
        st.success("✅ Completed companies: {}".format(", ".join(row["company_name"] for row in complete_companies)))
    selected = st.multiselect("Select one or more Healthcare companies", list(labels), key="sample1_company_selection")
    if selected:
        st.caption("Selected local chunks: {}".format(sum(chunk_counts.get(labels[label], 0) for label in selected)))
    col1, col2 = st.columns([1, 1])
    with col1:
        top_k = st.number_input("Best chunks per question", min_value=1, max_value=5, value=3, step=1, key="sample1_top_k")
    with col2:
        resume = st.checkbox("Resume completed company/question work", value=True, key="sample1_resume")
    st.caption("Each question is scored 0–5 and displayed as 0–100. If no chunk directly answers it, the result is shown as '-'.")
    if st.button("Start sample1_test scoring", type="primary", disabled=not selected, key="sample1_start"):
        root = Path(__file__).resolve().parent
        command = [sys.executable, "-u", str(root / "scripts" / "score_healthcare_question_set_offline.py"),
                   "--question-set", str(root / "artifacts" / "sample1_test_150.txt"), "--top-k", str(int(top_k))]
        if resume and not fresh_run:
            command.append("--resume")
        for label in selected:
            command.extend(["--company-id", labels[label]])
        environment = dict(os.environ, OLLAMA_MODEL=selected_model, PYTHONPATH=str(root / "src") + os.pathsep + str(root / "scripts"))
        output = st.empty()
        lines = []
        with st.status("Scoring sample1_test for selected companies…", expanded=True) as status:
            with subprocess.Popen(command, cwd=root, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1) as process:
                for line in process.stdout:
                    lines.append(line.rstrip())
                    output.code("\n".join(lines[-30:]))
                exit_code = process.wait()
            if exit_code == 0:
                status.update(label="sample1_test scoring complete", state="complete")
                st.success("Scores and AI evidence were saved for the selected companies.")
            else:
                status.update(label="sample1_test scoring failed", state="error")
                st.error("\n".join(lines[-10:]) or "The scoring process failed.")
    st.subheader("Saved sample1_test results")
    if not results_path.exists():
        st.caption("No local results have been saved yet.")
        return
    results = json.loads(results_path.read_text(encoding="utf-8"))
    selected_ids = {labels[label] for label in selected}
    visible = [row for row in results if not selected_ids or row["company_id"] in selected_ids]
    summary = []
    for company_id in sorted({row["company_id"] for row in visible}):
        rows = [row for row in visible if row["company_id"] == company_id]
        scores = [candidate["raw_score"] for row in rows for candidate in row["candidates"] if candidate["raw_score"] != "-"]
        summary.append({"Company": rows[0]["company_name"], "Questions": len(rows), "Scored evidence chunks": len(scores), "Average raw score": round(sum(scores) / len(scores), 2) if scores else "-"})
    if summary:
        st.dataframe(pd.DataFrame(summary), use_container_width=True, hide_index=True)
    for row in visible:
        with st.expander("{} · {}".format(row["company_name"], row["question_id"]), expanded=False):
            st.write(row["question"])
            evidence = [candidate for candidate in row["candidates"] if candidate["raw_score"] != "-"]
            if not evidence:
                st.write("Score: -")
                st.caption("No retrieved chunk directly answered this question.")
            for candidate in evidence:
                st.markdown("**Score:** {}/5 · **{} / 100** · pages {}–{}".format(candidate["raw_score"], candidate["score_100"], candidate["page_start"], candidate["page_end"]))
                st.write(candidate["rationale"])
                st.caption("Evidence: {}".format(candidate["evidence_quote"]))
                st.caption("Chunk ID: {}".format(candidate["chunk_id"]))


@st.fragment(run_every="10s")
def render_live_progress(current_settings, document_id, tracking_only=False):
    try:
        progress = get_document_progress(current_settings, document_id)
    except PipelineProcessingError as exc:
        st.error("Could not refresh processing progress: {}".format(exc))
        return
    st.write(
        "Document **{}** · stage **{}** · database status **{}** · attempt {}/{}".format(
            str(document_id)[:8],
            progress.stage,
            progress.job_status,
            progress.attempt_count,
            progress.max_attempts,
        )
    )
    if progress.error_message:
        with st.expander("Failure diagnostics", expanded=True):
            st.error(progress.error_message)
            st.caption("Error code: {} · failing stage: {}".format(progress.error_code or "unknown", progress.stage))
            st.caption("This is the saved database error for this job; it is not a generic client-side message.")
            if progress.checkpoint:
                st.json(progress.checkpoint)
    if progress.lease_expires_at:
        st.caption("Worker lease expires at {} UTC.".format(progress.lease_expires_at.isoformat()))
        if not tracking_only and progress.job_status == "running" and progress.lease_expires_at <= datetime.now(timezone.utc):
            st.warning(
                "The worker lease expired. If no other worker is running, resume the saved job here."
            )
            if st.button("Resume saved job in Streamlit", key="resume_job_" + str(progress.job_id)):
                try:
                    with st.spinner("Resuming saved question generation and indexing…"):
                        resume_status = st.status("Resuming saved processing job…", expanded=True)
                        result = run_pipeline_with_ui_progress(
                            current_settings, progress.job_id, resume_status
                        )
                        resume_status.update(label="Saved processing job completed", state="complete")
                    st.success(
                        "Resumed job: processed {} question chunks and indexed {} chunks.".format(
                            result.chunks_processed_for_questions,
                            result.newly_indexed_chunks,
                        )
                    )
                    st.rerun()
                except PipelineProcessingError as exc:
                    st.error("Could not resume saved job: {}".format(exc))
    if progress.chunk_count:
        st.progress(
            min(progress.question_checkpoints / progress.chunk_count, 1.0),
            text="Question generation: {} / {} chunks checkpointed".format(
                min(progress.question_checkpoints, progress.chunk_count),
                progress.chunk_count,
            ),
        )
        st.progress(
            min(progress.indexed_chunk_count / progress.chunk_count, 1.0),
            text="Qdrant indexing: {} / {} chunks indexed".format(
                progress.indexed_chunk_count,
                progress.chunk_count,
            ),
        )
    st.caption(
        "{} question candidates saved ({} flagged for unmatched quotations).".format(
            progress.candidate_count,
            progress.invalid_candidate_count,
        )
    )
    if tracking_only and progress.job_status == "completed":
        import psycopg
        from cis_fin.postgres import secure_postgres_dsn

        try:
            with psycopg.connect(
                secure_postgres_dsn(current_settings.database_url), connect_timeout=5
            ) as connection:
                total, reviewed, scored_questions = connection.execute(
                    """SELECT count(*),
                              count(*) FILTER (WHERE e.ai_confidence IS NOT NULL OR e.ai_score IS NOT NULL),
                              count(DISTINCT e.question_id) FILTER (WHERE e.ai_score IS NOT NULL)
                       FROM healthcare_custom_question_evidence e
                       JOIN chunks ch USING (chunk_id)
                       WHERE ch.company_id = (SELECT company_id FROM documents WHERE document_id = %s)""",
                    (document_id,),
                ).fetchone()
            if total:
                st.progress(reviewed / total, text=f"Healthcare evidence reviewed: {reviewed}/{total} retrieved passages")
                st.caption(f"{scored_questions}/46 questions with a saved score.")
            else:
                st.caption("No Healthcare evidence candidates have been saved yet.")
        except psycopg.Error:
            st.warning("Healthcare scoring progress is currently unavailable.")
    if not tracking_only and progress.job_status in ("running", "queued", "retry_wait"):
        if st.button("Stop this job", key="stop_job_" + str(progress.job_id)):
            try:
                cancel_document_job(current_settings, progress.job_id)
                st.warning("Stop requested. The worker will release the lease at the next batch boundary.")
                st.rerun()
            except PipelineProcessingError as exc:
                st.error(str(exc))
    if progress.job_status == "completed":
        st.success("All configured processing stages completed.")
        if progress.candidate_count == 0 and progress.indexed_chunk_count:
            st.warning("This job completed indexing but saved no question candidates.")
            if st.button("Regenerate questions", key="regenerate_questions_" + str(progress.job_id)):
                try:
                    reset_zero_candidate_job(current_settings, progress.job_id)
                    with st.spinner("Regenerating questions from saved chunks…"):
                        regenerate_status = st.status("Regenerating grounded questions…", expanded=True)
                        result = run_pipeline_with_ui_progress(
                            current_settings, progress.job_id, regenerate_status
                        )
                        regenerate_status.update(label="Question regeneration completed", state="complete")
                    st.success(
                        "Regeneration completed: saved {} question candidates.".format(
                            result.question_candidates_created
                        )
                    )
                    st.rerun()
                except PipelineProcessingError as exc:
                    st.error("Could not regenerate questions: {}".format(exc))
    elif progress.job_status == "retry_wait":
        st.warning("A stage failed and is waiting for its configured retry backoff.")
    elif progress.job_status == "failed":
        st.error("The job reached its retry limit and needs owner review.")
        if st.button("Retry failed job", key="retry_failed_job_" + str(progress.job_id)):
            try:
                retry_failed_document_job(current_settings, progress.job_id)
                with st.spinner("Retrying saved questions and vector indexing…"):
                    retry_status = st.status("Retrying saved downstream job…", expanded=True)
                    result = run_pipeline_with_ui_progress(current_settings, progress.job_id, retry_status)
                    retry_status.update(label="Saved job completed", state="complete")
                st.success(
                    "Retry completed: saved {} question candidates and indexed {} chunks.".format(
                        result.question_candidates_created,
                        result.newly_indexed_chunks,
                    )
                )
                st.rerun()
            except PipelineProcessingError as exc:
                st.error("Could not retry failed job: {}".format(exc))
    elif progress.job_status == "cancelled":
        if st.button("Start paused job", key="start_paused_job_" + str(progress.job_id)):
            try:
                resume_paused_document_job(current_settings, progress.job_id)
                st.rerun()
            except PipelineProcessingError as exc:
                st.error("Could not start paused job: {}".format(exc))
    elif progress.job_status == "running" and (
        not progress.lease_expires_at or progress.lease_expires_at > datetime.now(timezone.utc)
    ):
        st.info("Processing is active. This panel refreshes automatically every 10 seconds.")


with st.sidebar:
    st.markdown("### 📚 CIS-FIN")
    st.caption("Evidence-grounded research workspace")
    st.divider()
    st.write("**Signed in as**")
    st.info(st.session_state["authenticated_user"])
    if st.button("Sign out", use_container_width=True):
        st.session_state.pop("authenticated_user", None)
        st.rerun()
    st.divider()
    st.caption("Processing capacity")
    st.metric("Concurrent jobs", Settings.from_env().max_concurrent_ingestions)
    st.caption("Jobs are checkpointed and can be resumed safely.")
    workspace_page = st.radio(
        "Researcher page",
        options=("Document ingestion", "Healthcare · sample1_test"),
        key="researcher_workspace_page",
    )
    st.divider()
    st.caption("Read-only PostgreSQL export")
    if st.button("Prepare database download", use_container_width=True):
        try:
            with st.spinner("Reading PostgreSQL tables…"):
                database_export = export_postgres_json(Settings.from_env())
            st.session_state["database_export_json"] = json.dumps(
                database_export, ensure_ascii=False, indent=2, default=str
            )
            st.session_state["database_export_ready_at"] = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            st.success("Database export prepared.")
        except Exception as exc:
            st.error("Could not prepare database export: {}".format(type(exc).__name__))
    if st.session_state.get("database_export_json"):
        st.download_button(
            "Download PostgreSQL JSON backup",
            data=st.session_state["database_export_json"],
            file_name="cis-fin-postgresql-{}.json".format(st.session_state.get("database_export_ready_at", "export")),
            mime="application/json",
            use_container_width=True,
            key="download_postgresql_json_backup",
        )

if workspace_page == "Healthcare · sample1_test":
    render_sample1_test_page(Settings.from_env())
    st.stop()

st.markdown(
    '<div class="hero"><h1>CIS-FIN Research Pipeline</h1>'
    '<p>Upload reports, extract evidence, generate grounded questions, and index research data.</p></div>',
    unsafe_allow_html=True,
)
st.warning(
    "This workspace does not create cloud accounts or issue database credentials. "
    "The project owner must provision managed services and share credentials securely."
)

settings = Settings.from_env()
st.markdown('<div class="section-label">System readiness</div>', unsafe_allow_html=True)
configuration = (
    ("Managed PostgreSQL", settings.database_url is not None),
    (
        "Qdrant",
        settings.qdrant_url is not None
        and (
            "localhost" in settings.qdrant_url
            or "127.0.0.1" in settings.qdrant_url
            or settings.qdrant_api_key is not None
        ),
    ),
    ("S3-compatible storage", settings.s3_bucket is not None),
)
metrics = st.columns(len(configuration))
for metric, (label, configured) in zip(metrics, configuration):
    with metric:
        st.metric(label, "Ready" if configured else "Missing", delta=None)

with st.expander("Run connectivity checks", expanded=False):
    st.caption("These checks are read-only and do not upload, modify, or delete data.")
    checks = (
        ("Test PostgreSQL", check_database),
        ("Test Qdrant", check_qdrant),
        ("Test object storage", check_storage),
    )
    columns = st.columns(len(checks))
    for column, (label, check) in zip(columns, checks):
        with column:
            if st.button(label, use_container_width=True):
                result = check(settings)
                (st.success if result.ok else st.error)(result.message)

with st.expander("Download PostgreSQL database", expanded=True):
    st.caption("Creates a read-only JSON export of all public PostgreSQL tables and rows.")
    if st.button("Prepare database download", key="prepare_database_download_main"):
        try:
            with st.spinner("Reading PostgreSQL tables…"):
                database_export = export_postgres_json(settings)
            st.session_state["database_export_json"] = json.dumps(
                database_export, ensure_ascii=False, indent=2, default=str
            )
            st.session_state["database_export_ready_at"] = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            st.success("Database export prepared.")
        except Exception as exc:
            st.error("Could not prepare database export: {}".format(type(exc).__name__))
    if st.session_state.get("database_export_json"):
        st.download_button(
            "Download PostgreSQL JSON backup",
            data=st.session_state["database_export_json"],
            file_name="cis-fin-postgresql-{}.json".format(st.session_state.get("database_export_ready_at", "export")),
            mime="application/json",
            key="download_postgresql_json_backup_main",
        )
st.markdown('<div class="section-label">Step 1 · Source document</div>', unsafe_allow_html=True)
st.subheader("Start a new research document")
st.caption("Each test performs only a read operation. No upload, collection creation, ingestion, or deletion is performed.")
st.caption(
    "Choose a PDF from your browser. It is sent to this local Streamlit server, then stored in the configured "
    "object-storage bucket and its metadata/chunks are written to PostgreSQL only after you submit."
)
st.caption("Company and report details are detected from the PDF and verified against the local BSE/NSE MasterEquity list. An Excel workbook is optional.")
engine = st.selectbox(
    "Extraction engine",
    options=available_extractors(),
    index=available_extractors().index("docling"),
    key="extraction_engine_docling_default",
)
if engine == "mineru":
    st.warning("MinerU is not integrated in this release. Select Docling or PyMuPDF.")
if engine == "docling":
    st.info("Docling is the default structured PDF extractor. PyMuPDF remains available as a fallback.")

uploaded_pdf = st.file_uploader(
    "Choose your annual report or other source PDF",
    type=["pdf"],
    accept_multiple_files=False,
    help="Maximum upload size is 100 MB per PDF.",
)
project_root = Path(__file__).resolve().parent
configured_workbook = os.environ.get("CIS_FIN_METADATA_WORKBOOK", "").strip()
metadata_workbook_path = Path(configured_workbook).expanduser() if configured_workbook else Path("data/company_metadata.xlsx")
if not metadata_workbook_path.is_absolute():
    metadata_workbook_path = project_root / metadata_workbook_path

workbook_metadata_ready = False
if metadata_workbook_path.is_file():
    workbook_signature = (metadata_workbook_path.stat().st_size, metadata_workbook_path.stat().st_mtime_ns)
    if metadata_workbook_path.suffix.lower() != ".xlsx":
        st.error("CIS_FIN_METADATA_WORKBOOK must point to an .xlsx file; legacy .xls is not supported.")
    elif workbook_signature[0] > 20 * 1024 * 1024:
        st.error("The local Excel metadata workbook exceeds the 20 MB limit.")
    else:
        if st.session_state.get("workbook_metadata_signature") != workbook_signature:
            st.session_state["workbook_metadata_signature"] = workbook_signature
            st.session_state["metadata_analysis_error"] = None
            st.session_state["metadata_analysis_complete"] = False
            st.session_state.pop("nifty_lookup_source", None)
            st.session_state.pop("nse_classification_source", None)
            st.session_state.pop("nifty_lookup_match", None)
            st.session_state.pop("workbook_metadata_warning", None)
            try:
                try:
                    with st.spinner("Reading local Excel workbook with {}…".format(settings.ollama_model)):
                        metadata = suggest_workbook_metadata(
                            metadata_workbook_path,
                            settings.ollama_base_url,
                            settings.ollama_model,
                        )
                except ReportMetadataError as model_error:
                    metadata = extract_basic_workbook_metadata(metadata_workbook_path, metadata_workbook_path.name)
                    st.session_state["workbook_metadata_warning"] = (
                        "Ollama metadata was unavailable; labeled spreadsheet cells were used where possible: {}".format(model_error)
                    )
                detected = {
                    "company_name_input": metadata.company_name,
                    "ticker_symbol_input": metadata.ticker_symbol,
                    "sector_input": metadata.sector,
                    "industry_input": metadata.industry,
                    "document_title_input": metadata.document_title or metadata_workbook_path.stem,
                    "document_type_input": (
                        metadata.document_type
                        if metadata.document_type in (
                            "annual_report",
                            "integrated_report",
                            "sustainability_report",
                            "investor_presentation",
                            "earnings_call_transcript",
                            "official_disclosure",
                            "other",
                        )
                        else "annual_report"
                    ),
                    "fiscal_year_input": metadata.fiscal_year,
                }
                for key, value in detected.items():
                    st.session_state[key] = value
                st.session_state["workbook_metadata_complete"] = True
            except ReportMetadataError as exc:
                st.session_state["workbook_metadata_warning"] = str(exc)
                st.session_state["workbook_metadata_complete"] = False

        workbook_metadata_ready = bool(st.session_state.get("workbook_metadata_complete"))
        st.caption("Optional local metadata workbook: {}".format(metadata_workbook_path))
        if st.session_state.get("workbook_metadata_warning"):
            st.warning("Excel metadata note: {}".format(st.session_state["workbook_metadata_warning"]))
        elif workbook_metadata_ready:
            st.success("Company and report details were read from the local Excel workbook. Review the values before submission.")
else:
    st.info(
        "No optional Excel metadata workbook is configured. The app will use the uploaded PDF with "
        "the local BSE/NSE MasterEquity list for company, ticker, sector, and industry metadata." 
    )
inspected_page_count = None
detected_index_entries = []
if uploaded_pdf and uploaded_pdf.size <= 100 * 1024 * 1024:
    uploaded_bytes = uploaded_pdf.getvalue()
    upload_checksum = hashlib.sha256(uploaded_bytes).hexdigest()
    try:
        with tempfile.TemporaryDirectory(prefix="cis-fin-inspect-") as temp_dir:
            inspect_path = Path(temp_dir) / "selected.pdf"
            with inspect_path.open("wb") as target:
                target.write(uploaded_bytes)
            inspected_page_count = pdf_page_count(inspect_path)
            opening_page_limit = min(7, inspected_page_count)
            index_signature = "{}:{}".format(upload_checksum, engine)
            if st.session_state.get("index_analysis_signature") != index_signature:
                # Docling is expensive to initialize. Read the first seven pages
                # once and reuse the result for TOC detection and metadata.
                inspection_engine, index_pages = extract_opening_pages_with_fallback(
                    inspect_path, engine, opening_page_limit
                )
                if inspection_engine != engine:
                    st.warning(
                        "Docling did not return readable opening-page text, so PyMuPDF was used for metadata detection. "
                        "Docling remains selected for report processing."
                    )
                detected_index_entries = detect_index_entries(index_pages)
                st.session_state["detected_index_entries"] = detected_index_entries
                st.session_state["opening_source_text"] = "\n\n".join(
                    "Page {}:\n{}".format(page.page_number, page.text)
                    for page in index_pages
                    if page.text.strip()
                )
                st.session_state["company_opening_text"] = "\n".join(
                    page.text for page in index_pages
                )
                st.session_state["index_analysis_signature"] = index_signature
            detected_index_entries = st.session_state.get("detected_index_entries", [])
        st.caption("PDF contains {} pages.".format(inspected_page_count))
        if not workbook_metadata_ready and st.session_state.get("metadata_analysis_checksum") != upload_checksum:
            st.session_state["metadata_analysis_checksum"] = upload_checksum
            st.session_state.pop("nifty_lookup_source", None)
            st.session_state.pop("nse_classification_source", None)
            st.session_state.pop("nifty_lookup_match", None)
            st.session_state.pop("nifty_lookup_error", None)
            st.session_state["metadata_analysis_error"] = None
            try:
                with tempfile.TemporaryDirectory(prefix="cis-fin-metadata-") as temp_dir:
                    analysis_path = Path(temp_dir) / "report.pdf"
                    analysis_path.write_bytes(uploaded_bytes)
                    with st.spinner("Reading report details locally with {}…".format(settings.ollama_model)):
                        try:
                            metadata = suggest_report_metadata(
                                analysis_path,
                                settings.ollama_base_url,
                                settings.ollama_model,
                                page_limit=opening_page_limit,
                                engine=inspection_engine,
                                source_text=st.session_state.get("opening_source_text", ""),
                            )
                        except ReportMetadataError as model_error:
                            metadata = extract_basic_report_metadata(
                                analysis_path,
                                uploaded_pdf.name,
                                engine=engine,
                                source_text=st.session_state.get("opening_source_text", ""),
                            )
                            st.session_state["metadata_analysis_error"] = "Automatic model metadata was unavailable; opening-page extraction was used: {}".format(model_error)
                    opening_text = st.session_state.get("opening_source_text", "")
                    company_opening_text = st.session_state.get("company_opening_text", "")
                master_company = None
                try:
                    # Prefer an unambiguous issuer in the uploaded filename.
                    # Qwen can mistake a hospital, customer, or peer mentioned
                    # in the report for the report issuer.
                    master_company = find_master_equity_hint(uploaded_pdf.name)
                except NiftyLookupError:
                    try:
                        master_company = lookup_master_equity(metadata.company_name, metadata.ticker_symbol)
                    except NiftyLookupError:
                        try:
                            master_company = find_master_equity_in_text(company_opening_text)
                        except NiftyLookupError:
                            try:
                                master_company = lookup_local_nifty500(metadata.company_name, metadata.ticker_symbol)
                            except NiftyLookupError:
                                try:
                                    master_company = lookup_local_nifty500(uploaded_pdf.name)
                                except NiftyLookupError:
                                    pass
                reference_company = master_company
                detected = {
                    "company_name_input": reference_company.company_name if reference_company else metadata.company_name,
                    "ticker_symbol_input": reference_company.symbol if reference_company else metadata.ticker_symbol,
                    "sector_input": (reference_company.sector or metadata.sector) if reference_company else metadata.sector,
                    "industry_input": (reference_company.industry or metadata.industry) if reference_company else metadata.industry,
                    "document_title_input": metadata.document_title or uploaded_pdf.name.rsplit(".", 1)[0],
                    "document_type_input": (
                        metadata.document_type
                        if metadata.document_type in (
                            "annual_report",
                            "integrated_report",
                            "sustainability_report",
                            "investor_presentation",
                            "earnings_call_transcript",
                            "official_disclosure",
                            "other",
                        )
                        else "annual_report"
                    ),
                    "fiscal_year_input": metadata.fiscal_year,
                }
                if master_company:
                    # The supplied MasterEquity file is the authoritative local
                    # company reference for this workflow; do not replace its NSE
                    # preferred/BSE fallback symbol with a remote lookup.
                    st.session_state["nifty_lookup_source"] = str(master_company.source_url)
                    st.session_state["nse_classification_source"] = "BSE/NSE MasterEquity list"
                    st.session_state["nifty_lookup_match"] = master_company.company_name
                for key, value in detected.items():
                    st.session_state[key] = value
                st.session_state["metadata_analysis_complete"] = True
            except ReportMetadataError as exc:
                st.session_state["metadata_analysis_error"] = str(exc)
                st.session_state["metadata_analysis_complete"] = False
    except (ExtractionError, OSError) as exc:
        st.error(str(exc))
elif uploaded_pdf:
    st.error("This PDF exceeds the 100 MB per-file limit.")

if uploaded_pdf and not workbook_metadata_ready and st.session_state.get("metadata_analysis_error"):
    st.warning(
        "Automatic metadata detection did not finish: {} You can enter the report details below; "
        "this does not prevent local PDF extraction.".format(st.session_state["metadata_analysis_error"])
    )
elif uploaded_pdf and not workbook_metadata_ready and st.session_state.get("metadata_analysis_complete"):
    st.success(
        "Company and report details were suggested from the first four pages using local Ollama. "
        "Please review and correct them before submission. Sector and industry are suggestions, not verified classifications."
    )
    if not st.session_state.get("ticker_symbol_input", "").strip():
        st.warning("The ticker was not detected automatically.")
        if st.button("Retry automatic metadata detection", key="retry_metadata_detection"):
            st.session_state.pop("metadata_analysis_checksum", None)
            st.session_state["metadata_analysis_complete"] = False
            st.rerun()

if uploaded_pdf and st.session_state.get("nifty_lookup_match"):
            st.info(
        "Verified {} against the local BSE/NSE MasterEquity list. "
        "Sources: Nifty constituents — {}; web classifications — {}. "
        "Review the values before submitting.".format(
            st.session_state["nifty_lookup_match"],
            st.session_state["nifty_lookup_source"],
            st.session_state.get("nse_classification_source") or "no Tavily result; add TAVILY_API_KEY to .env",
        )
    )
elif uploaded_pdf and st.session_state.get("nifty_lookup_error"):
    st.caption("Nifty lookup note: {}".format(st.session_state["nifty_lookup_error"]))

if uploaded_pdf and inspected_page_count:
    st.markdown('<div class="section-label">Step 2 · Select pages</div>', unsafe_allow_html=True)
    # Include the content checksum so Streamlit cannot reuse page-range widget
    # state from a different PDF with the same filename and size.
    page_widget_key = "{}:{}:{}".format(uploaded_pdf.name, uploaded_pdf.size, upload_checksum[:16])
    raw_index_entries = st.session_state.get("detected_index_entries", [])
    raw_index_entries = map_printed_pages_to_pdf(raw_index_entries, inspected_page_count)
    detected_index_entries = []
    clipped_index_entries = 0
    for entry in raw_index_entries:
        start_page = int(entry.start_page)
        end_page = int(entry.end_page)
        if start_page > inspected_page_count or end_page < 1:
            clipped_index_entries += 1
            continue
        safe_start = max(1, start_page)
        safe_end = min(inspected_page_count, end_page)
        if (safe_start, safe_end) != (start_page, end_page):
            clipped_index_entries += 1
        if safe_start <= safe_end:
            detected_index_entries.append(replace(entry, start_page=safe_start, end_page=safe_end))
    if clipped_index_entries:
        st.warning(
            "Some table-of-contents page ranges exceeded this PDF's {} pages and were adjusted before processing.".format(
                inspected_page_count
            )
        )
    chunking_mode = st.radio(
        "Page chunking method",
        options=("Page number range", "Table of contents / index", "Document headers"),
        horizontal=True,
        key="chunking_mode_" + page_widget_key,
    )
    selected_ranges = []
    if chunking_mode == "Document headers":
        with tempfile.TemporaryDirectory(prefix="cis-fin-headers-") as temp_dir:
            header_path = Path(temp_dir) / "report.pdf"
            header_path.write_bytes(uploaded_bytes)
            with st.spinner("Reading document headers across the PDF…"):
                header_entries = detect_header_entries(
                    list(stream_pdf_pages(header_path, engine=engine, page_start=1, page_end=inspected_page_count))
                )
        if header_entries:
            st.info("Headers were detected from the physical PDF pages. Select one or more ranges and verify the first page of each section.")
            for index, entry in enumerate(header_entries):
                checked = st.checkbox(
                    "{} · PDF pages {}–{}".format(entry.title, entry.start_page, entry.end_page),
                    key="header_entry_{}_{}".format(page_widget_key, index),
                )
                if checked:
                    selected_ranges.append((entry.start_page, entry.end_page))
            if selected_ranges:
                selected_ranges = merge_page_ranges(selected_ranges)
                selected_page_start = selected_ranges[0][0]
                selected_page_end = selected_ranges[-1][1]
                st.success("Selected header ranges: {}.".format(", ".join("{}–{}".format(a, b) for a, b in selected_ranges)))
            else:
                selected_page_start = 1
                selected_page_end = inspected_page_count
                st.caption("No header range selected yet; the manual page range below will be used.")
        else:
            st.warning("No reliable document headers were detected. Use the manual page range.")
            selected_page_start = 1
            selected_page_end = inspected_page_count
    elif chunking_mode == "Table of contents / index" and detected_index_entries:
        st.info("Index/contents entries were detected. Select one or more sections; only their PDF page ranges will be chunked.")
        for index, entry in enumerate(detected_index_entries):
            checked = st.checkbox(
                "{} · PDF pages {}–{} (contents page {})".format(entry.title, entry.start_page, entry.end_page, entry.index_page),
                key="index_entry_{}_{}".format(page_widget_key, index),
            )
            if checked:
                selected_ranges.append((entry.start_page, entry.end_page))
        if selected_ranges:
            selected_ranges = merge_page_ranges(selected_ranges)
            selected_page_start = selected_ranges[0][0]
            selected_page_end = selected_ranges[-1][1]
            st.success("Selected ranges: {}. Overlapping ranges were merged.".format(", ".join("{}–{}".format(a, b) for a, b in selected_ranges)))
        else:
            selected_page_start = 1
            selected_page_end = inspected_page_count
            st.caption("No index entry selected yet; the manual page range below will be used.")
    elif chunking_mode == "Table of contents / index":
        st.caption("No contents page was detected in the first 20 pages. Use the manual range below.")
        selected_page_start = 1
        selected_page_end = inspected_page_count
    if chunking_mode == "Page number range" or (
        chunking_mode == "Table of contents / index" and not detected_index_entries
    ):
        lower_column, upper_column = st.columns(2)
        with lower_column:
            selected_page_start = st.number_input("First page to process", min_value=1, max_value=inspected_page_count, value=1, step=1, key="page_start_" + page_widget_key)
        with upper_column:
            selected_page_end = st.number_input("Last page to process", min_value=1, max_value=inspected_page_count, value=inspected_page_count, step=1, key="page_end_" + page_widget_key)
    st.caption("Only pages {}–{} will be extracted and chunked. Citations retain their original PDF page numbers.".format(selected_page_start, selected_page_end))
    selected_page_ranges = selected_ranges or [(int(selected_page_start), int(selected_page_end))]
else:
    selected_page_start = None
    selected_page_end = None
    selected_page_ranges = None

with st.form("pdf_ingestion_form", clear_on_submit=False):
    st.markdown('<div class="step-card"><strong>Step 2 · Confirm report details</strong><br><small>These values may be suggested from the PDF and local BSE/NSE MasterEquity list. Review them before processing.</small></div>', unsafe_allow_html=True)
    left, right = st.columns(2, gap="large")
    with left:
        company_name = st.text_input("Company name", key="company_name_input")
        sector = st.text_input("Sector", key="sector_input")
        document_title = st.text_input("Document title", key="document_title_input")
        fiscal_year = st.text_input("Fiscal year", key="fiscal_year_input")
    with right:
        ticker_symbol = st.text_input("Ticker symbol", key="ticker_symbol_input")
        industry = st.text_input("Industry", key="industry_input")
        document_type = st.selectbox(
            "Document type",
            options=(
                "annual_report",
                "integrated_report",
                "sustainability_report",
                "investor_presentation",
                "earnings_call_transcript",
                "official_disclosure",
                "other",
            ),
            key="document_type_input",
        )
        source_url = st.text_input("Official source URL (optional)")
    source_classification = st.selectbox(
        "Source classification",
        options=("public_source", "confidential_research"),
        help="Only upload confidential notes if authorized and the storage provider is approved for them.",
    )
    submitted = st.form_submit_button("🚀 Upload and start processing", use_container_width=True)

if submitted:
    if not uploaded_pdf:
        st.error("Choose a PDF before submitting.")
    elif uploaded_pdf.size <= 0:
        st.error("The uploaded PDF is empty.")
    elif not all(value.strip() for value in (company_name, ticker_symbol, document_title)):
        st.error("Confirm the company name, ticker symbol, and document title. Use the Nifty lookup if the ticker is missing.")
    elif not inspected_page_count:
        st.error("Upload a valid PDF so the page range can be checked.")
    elif selected_page_end < selected_page_start:
        st.error("The last page must be greater than or equal to the first page.")
    elif engine == "mineru":
        st.error("MinerU is not integrated. Select PyMuPDF or an installed Docling adapter.")
    else:
        progress = st.status("Uploading original and extracting selected pages…", expanded=True)
        try:
            pending_migrations = run_migrations(
                settings,
                Path(__file__).resolve().parent / "migrations",
                apply=False,
            )
            if pending_migrations:
                raise MigrationError(
                    "Database schema is not current. Review `python -m cis_fin.cli migrate --dry-run`, "
                    "then apply migrations before uploading."
                )
            lookup_suffix = (
                "; official Nifty lookup: {}; web classification sources: {}".format(
                    st.session_state.get("nifty_lookup_source"),
                    st.session_state.get("nse_classification_source") or "not available",
                )
                if st.session_state.get("nifty_lookup_match")
                else ""
            )
            company_id, company_created = register_detected_company(
                settings,
                ticker_symbol,
                company_name,
                sector.strip() or "Unclassified (requires review)",
                industry.strip() or "Unclassified (requires review)",
                "Auto-detected from PDF {} (SHA-256 {})".format(
                    uploaded_pdf.name,
                    upload_checksum,
                ) + lookup_suffix,
                official_exchange_lookup=bool(st.session_state.get("nifty_lookup_match")),
            )
            with tempfile.TemporaryDirectory(prefix="cis-fin-upload-") as temp_dir:
                pdf_path = Path(temp_dir) / "upload.pdf"
                with pdf_path.open("wb") as target:
                    target.write(uploaded_bytes)
                request = DocumentRequest(
                    company_id=company_id,
                    title=document_title.strip(),
                    document_type=document_type,
                    path=pdf_path,
                    engine=engine,
                    fiscal_year=fiscal_year.strip() or None,
                    source_url=source_url.strip() or None,
                    source_classification=source_classification,
                    page_start=int(selected_page_start),
                    page_end=int(selected_page_end),
                    page_ranges=selected_page_ranges,
                )
                postgres_store = PostgresIngestionStore(settings)
                object_store = S3ObjectStore(settings)
                result = ingest_pdf(
                    request,
                    postgres_store,
                    object_store,
                    batch_size=100,
                )
                st.session_state["last_ingested_document_id"] = str(result.document_id)
                pipeline_result = None
                if result.duplicate and result.existing_stage in (
                    "registered",
                    "stored",
                    "extracted",
                    "chunked",
                    "questions",
                    "embedded",
                    "indexed",
                ):
                    # A repeated upload can intentionally expand or narrow the
                    # saved page window before extraction or downstream resume.
                    postgres_store.update_processing_page_range(
                        result.job_id,
                        int(selected_page_start),
                        int(selected_page_end),
                    )
                if (
                    result.duplicate
                    and result.existing_status in ("queued", "failed", "retry_wait")
                    and result.existing_stage in ("registered", "stored", "extracted")
                ):
                    result = resume_extraction_job(
                        result.job_id,
                        request,
                        postgres_store,
                        object_store,
                        batch_size=100,
                    )
                if not result.duplicate or (
                    result.existing_stage in ("chunked", "questions", "embedded", "indexed")
                    and result.existing_status in ("queued", "retry_wait")
                ):
                    pipeline_result = run_pipeline_with_ui_progress(settings, result.job_id, progress)
            recorded_start, recorded_end, recorded_chunks = record_chunked_upload(
                settings,
                result.document_id,
                result.checksum,
                uploaded_pdf.name,
                company_id,
                int(selected_page_start),
                int(selected_page_end),
                duplicate=result.duplicate,
            )
            if result.duplicate:
                progress.update(label="Existing document processing checked", state="complete")
                if pipeline_result is None:
                    st.warning(
                        "This file has already been uploaded and chunked from PDF pages {}–{}. "
                        "To add a different section, change the page range before uploading. "
                        "Existing job: {} (status {}, stage {}).".format(
                            recorded_start, recorded_end,
                            result.job_id,
                            result.existing_status or "unknown",
                            result.existing_stage or "unknown",
                        )
                    )
                else:
                    st.info("Duplicate source detected; resumed the saved downstream job without re-extracting the PDF.")
            else:
                progress.update(label="Questions and vector indexing complete", state="complete")
                if company_created:
                    st.info(
                        "Created a company profile from the PDF suggestions. It is marked pending review, "
                        "not as verified constituent data."
                    )
                st.success(
                    "Pages {}–{} of {} were processed. {} question candidates were saved for review; "
                    "{} chunks were indexed in Qdrant. Job {} is complete. Questions are not auto-approved.".format(
                        selected_page_start,
                        selected_page_end,
                        inspected_page_count,
                        pipeline_result.question_candidates_created if pipeline_result else 0,
                        pipeline_result.newly_indexed_chunks if pipeline_result else 0,
                        result.job_id,
                    )
                )
            st.session_state["last_ingested_document_id"] = str(result.document_id)
        except (
            IngestionError,
            MigrationError,
            ObjectStoreError,
            PipelineProcessingError,
            OSError,
            ValueError,
        ) as exc:
            progress.update(label="Ingestion did not complete", state="error")
            st.error(str(exc))

tracked_document = st.query_params.get("track_document")
if tracked_document:
    st.subheader("Saved job progress")
    try:
        tracked_document_id = uuid.UUID(tracked_document)
    except ValueError:
        st.error("The tracking link contains an invalid document ID.")
    else:
        render_live_progress(settings, tracked_document_id, tracking_only=True)

last_document_id = st.session_state.get("last_ingested_document_id")

if last_document_id:
    st.markdown('<div class="section-label">Step 3 · Results and review</div>', unsafe_allow_html=True)
    st.subheader("Processing and evidence review")
    render_live_progress(settings, uuid.UUID(last_document_id))
    st.subheader("Processed evidence")
    st.caption(
        "Grounded question candidates are generated automatically with local Ollama ({}), then chunks are embedded "
        "and indexed in Qdrant. Source text is not sent to a cloud model. Candidates require researcher review and are never auto-approved.".format(
            settings.ollama_model
        )
    )
    try:
        records = export_document_chunks(settings, uuid.UUID(last_document_id))
        if records:
            st.download_button(
                "Download evidence and question-candidates JSON",
                data=json.dumps(records, ensure_ascii=False, indent=2),
                file_name="document-{}-evidence.json".format(last_document_id[:8]),
                mime="application/json",
                key="download_question_evidence",
            )
            st.info(
                "JSON includes company, sector, industry, source/page citations, chunks and any generated candidates. "
                "Every candidate remains pending review; non-matching quotations are flagged invalid."
            )
            candidates = [
                (record, candidate)
                for record in records
                for candidate in record["question_candidates"]
            ]
            st.subheader("Review and edit generated questions")
            st.caption(
                "Edit the question or its quotation, then save. The app checks the quote against the original chunk. "
                "Edits remain pending review and are never auto-approved."
            )
            edit_notice = st.session_state.pop("question_edit_notice", None)
            if edit_notice:
                level, message = edit_notice
                getattr(st, level)(message)
            review_filter = st.selectbox(
                "Show candidates",
                options=("All candidates", "Invalid quotations", "Quotes matching source", "Pending review"),
                key="question_review_filter_" + last_document_id,
            )
            if review_filter == "Invalid quotations":
                candidates = [
                    item for item in candidates if item[1]["validation_status"] == "invalid"
                ]
            elif review_filter == "Quotes matching source":
                candidates = [
                    item for item in candidates if item[1]["validation_status"] != "invalid"
                ]
            elif review_filter == "Pending review":
                candidates = [
                    item for item in candidates if item[1]["review_status"] == "pending"
                ]

            if not candidates:
                st.info("No question candidates match this filter yet.")
            else:
                candidate_ids = [candidate["question_id"] for _, candidate in candidates]
                candidate_lookup = {
                    candidate["question_id"]: (record, candidate)
                    for record, candidate in candidates
                }
                selected_candidate_id = st.selectbox(
                    "Question candidate",
                    options=candidate_ids,
                    format_func=lambda candidate_id: "{} · pages {}–{} · {}".format(
                        "INVALID QUOTE"
                        if candidate_lookup[candidate_id][1]["validation_status"] == "invalid"
                        else "QUOTE MATCH",
                        candidate_lookup[candidate_id][0]["page_start"],
                        candidate_lookup[candidate_id][0]["page_end"],
                        "{} / {} · {}".format(
                            candidate_lookup[candidate_id][1].get("framework", "TOE"),
                            candidate_lookup[candidate_id][1].get("dimension", "unknown").title(),
                            candidate_lookup[candidate_id][1]["question"][:80],
                        ),
                    ),
                    key="question_review_candidate_" + last_document_id,
                )
                record, candidate = candidate_lookup[selected_candidate_id]
                if candidate["validation_status"] == "invalid":
                    st.warning(
                        "The saved quotation did not match the source text. Edit the quotation below to an exact "
                        "quote from this chunk; it will remain invalid until it matches."
                    )
                else:
                    st.success("The quotation matches source text. The candidate still needs human review.")
                st.markdown(
                    "**Framework:** {} · **Category:** {} · **Source pages:** {}–{} · **Chunk:** {}".format(
                        candidate.get("framework", "TOE"),
                        candidate.get("dimension", "unknown").title(),
                        record["page_start"],
                        record["page_end"],
                        record["chunk_index"],
                    )
                )
                with st.expander("View original source chunk", expanded=True):
                    st.text_area(
                        "Source text",
                        value=record["chunk_text"],
                        height=280,
                        disabled=True,
                        label_visibility="collapsed",
                        key="source_preview_" + selected_candidate_id,
                    )
                if candidate["review_status"] != "pending":
                    st.info(
                        "This candidate is {} and is read-only here. Editing is limited to pending candidates "
                        "so prior review decisions are preserved.".format(candidate["review_status"])
                    )
                else:
                    with st.form("edit_question_" + selected_candidate_id):
                        edited_question = st.text_area(
                            "Question",
                            value=candidate["question"],
                            height=100,
                            key="question_text_" + selected_candidate_id,
                        )
                        edited_quote = st.text_area(
                            "Evidence quotation",
                            value=candidate["evidence_quote"],
                            height=100,
                            key="evidence_quote_" + selected_candidate_id,
                        )
                        save_edit = st.form_submit_button("Save question and quotation")
                    if save_edit:
                        try:
                            edit_result = edit_question_candidate(
                                settings,
                                uuid.UUID(selected_candidate_id),
                                edited_question,
                                edited_quote,
                            )
                            for key in (
                                "question_text_" + selected_candidate_id,
                                "evidence_quote_" + selected_candidate_id,
                            ):
                                st.session_state.pop(key, None)
                            if edit_result.quote_matches_source:
                                st.session_state["question_edit_notice"] = (
                                    "success",
                                    "Edit saved. The quotation matches the source; the question remains pending human review.",
                                )
                            else:
                                st.session_state["question_edit_notice"] = (
                                    "warning",
                                    "Edit saved, but the quotation still does not match the source. It remains flagged invalid.",
                                )
                            st.rerun()
                        except QuestionReviewError as exc:
                            st.error(str(exc))
    except (CompanyLookupError, ValueError) as exc:
        st.error("Could not prepare the evidence export: {}".format(exc))
