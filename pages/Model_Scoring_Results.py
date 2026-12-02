"""Readable UI for offline AI scoring results grouped by company and question."""
import json
from pathlib import Path

import streamlit as st

from cis_fin.settings import Settings

ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = ROOT / "artifacts" / "healthcare_offline_results"

st.set_page_config(page_title="Model Scoring Results", page_icon="🧠", layout="wide")
st.title("🧠 Model Scoring Results")
st.caption("Question-level AI scores, evidence, confidence, and model provenance.")


@st.cache_data(ttl=10)
def load_result_files():
    result = []
    for path in sorted(RESULTS_DIR.glob("*_results*.json"), key=lambda item: item.stat().st_mtime, reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                result.append((path.name, data))
        except (OSError, ValueError):
            continue
    return result


files = load_result_files()
if not files:
    st.info("No offline scoring result files found yet.")
    st.stop()

file_name = st.selectbox("Result file", [name for name, _rows in files])
rows = dict(files)[file_name]
models = sorted({row.get("model") for row in rows if row.get("model")})
model_name = models[0] if models else Settings.from_env().ollama_model
run_started = rows[0].get("run_started_at_utc") if rows else None
run_ended = rows[0].get("run_ended_at_utc") if rows else None
run_seconds = rows[0].get("run_elapsed_seconds") if rows else None
companies = sorted({row.get("company_name", row.get("company_id", "Unknown")) for row in rows})
company_name = st.selectbox("Company", companies)
company_rows = [row for row in rows if row.get("company_name", row.get("company_id")) == company_name]

scores = []
for row in company_rows:
    scored = [item for item in row.get("candidates", []) if isinstance(item.get("raw_score"), int)]
    if scored:
        scores.append(sum(item["raw_score"] for item in scored) / len(scored))

col1, col2, col3, col4 = st.columns(4)
col1.metric("Company", company_name)
col2.metric("Questions", len(company_rows))
col3.metric("Scored questions", len(scores))
col4.metric("Average AI score", "{:.1f}/5".format(sum(scores) / len(scores)) if scores else "—")
st.info("Model used: **{}** · File: `{}`".format(model_name, file_name))
if run_started and run_ended:
    st.info("Run timeline · Start: **{}** · End: **{}** · Total: **{:.2f} seconds**".format(
        run_started, run_ended, float(run_seconds or 0)
    ))

st.subheader("Question scorecard")
for index, row in enumerate(company_rows, 1):
    candidates = row.get("candidates", [])
    scored = [item for item in candidates if isinstance(item.get("raw_score"), int)]
    score = sum(item["raw_score"] for item in scored) / len(scored) if scored else None
    label = "Q{} · {} · {}".format(index, row.get("question_id", ""), "{:.1f}/5".format(score) if score is not None else "No direct evidence")
    with st.expander(label, expanded=index == 1):
        st.markdown("**Question**")
        st.write(row.get("question", ""))
        st.caption("Model: {} · Evidence candidates: {} · Start: {} · End: {} · Duration: {:.2f}s".format(
            row.get("model", model_name), len(candidates), row.get("question_started_at_utc", "—"),
            row.get("question_ended_at_utc", "—"), float(row.get("question_elapsed_seconds", 0))
        ))
        if not candidates:
            st.warning("No matching evidence was found for this question.")
        for candidate_index, candidate in enumerate(candidates, 1):
            st.markdown("**Evidence {} · AI score: {}/5 · Confidence: {:.0%} · Start: {} · End: {} · Duration: {:.2f}s · Pages: {}–{}**".format(
                candidate_index, candidate.get("raw_score", "—"), float(candidate.get("confidence", 0)),
                candidate.get("started_at_utc", "—"), candidate.get("ended_at_utc", "—"),
                float(candidate.get("elapsed_seconds", 0)),
                candidate.get("page_start", "—"), candidate.get("page_end", "—")
            ))
            st.write(candidate.get("evidence_quote") or "No evidence quote returned.")
            if candidate.get("rationale") and candidate.get("rationale") != "-":
                st.caption("AI rationale: {}".format(candidate["rationale"]))
            st.markdown("**Source passage**")
            st.code(candidate.get("chunk_text", ""), language=None)

st.divider()
st.subheader("Qwen vs GPT-OSS · side-by-side comparison")
st.caption("The same question is shown on one line with each model's score and evidence below it.")


def find_model_file(model_slug):
    candidates = sorted(RESULTS_DIR.glob("*{}_results_{}.json".format("", model_slug)), key=lambda item: item.stat().st_mtime, reverse=True)
    return candidates[0] if candidates else None


qwen_path = next((p for p in RESULTS_DIR.glob("*.json") if "qwen3.5_9b" in p.name), None)
if qwen_path is None and (RESULTS_DIR / "sample1_test_results.json").exists():
    qwen_path = RESULTS_DIR / "sample1_test_results.json"
gpt_path = next((p for p in RESULTS_DIR.glob("*.json") if "gpt-oss_20b" in p.name and "partial" not in p.name and "before" not in p.name), None)
if qwen_path and gpt_path:
    qwen_rows = {row.get("question_id"): row for row in json.loads(qwen_path.read_text(encoding="utf-8"))}
    gpt_rows = {row.get("question_id"): row for row in json.loads(gpt_path.read_text(encoding="utf-8"))}
    comparison_ids = sorted(set(qwen_rows) & set(gpt_rows))
    comparison_company = st.selectbox("Comparison company", sorted({qwen_rows[q].get("company_name", "Unknown") for q in comparison_ids}), key="comparison_company")
    comparison_ids = [q for q in comparison_ids if qwen_rows[q].get("company_name") == comparison_company]
    question_id = st.selectbox("Comparison question", comparison_ids, key="comparison_question")
    left, right = st.columns(2)
    for column, label, row in ((left, "Qwen 3.5:9b", qwen_rows[question_id]), (right, "GPT-OSS 20b", gpt_rows[question_id])):
        with column:
            st.markdown("### {}".format(label))
            st.caption("Start: {} · End: {} · Duration: {:.2f}s".format(
                row.get("question_started_at_utc", "—"), row.get("question_ended_at_utc", "—"),
                float(row.get("question_elapsed_seconds", 0))
            ))
            scored = [c for c in row.get("candidates", []) if isinstance(c.get("raw_score"), int)]
            st.metric("Question score", "{:.1f}/5".format(sum(c["raw_score"] for c in scored) / len(scored)) if scored else "—")
            for index, candidate in enumerate(row.get("candidates", []), 1):
                st.markdown("**Chunk {} · {}/5 · confidence {:.0%} · start {} · end {} · duration {:.2f}s · pages {}–{}**".format(
                    index, candidate.get("raw_score", "—"), float(candidate.get("confidence", 0)),
                    candidate.get("started_at_utc", "—"), candidate.get("ended_at_utc", "—"),
                    float(candidate.get("elapsed_seconds", 0)),
                    candidate.get("page_start", "—"), candidate.get("page_end", "—")
                ))
                st.write(candidate.get("evidence_quote") or "No evidence returned.")
else:
    st.info("Run both model result files before using side-by-side comparison.")
