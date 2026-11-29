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

st.subheader("Question scorecard")
for index, row in enumerate(company_rows, 1):
    candidates = row.get("candidates", [])
    scored = [item for item in candidates if isinstance(item.get("raw_score"), int)]
    score = sum(item["raw_score"] for item in scored) / len(scored) if scored else None
    label = "Q{} · {} · {}".format(index, row.get("question_id", ""), "{:.1f}/5".format(score) if score is not None else "No direct evidence")
    with st.expander(label, expanded=index == 1):
        st.markdown("**Question**")
        st.write(row.get("question", ""))
        st.caption("Model: {} · Evidence candidates: {}".format(row.get("model", model_name), len(candidates)))
        if not candidates:
            st.warning("No matching evidence was found for this question.")
        for candidate_index, candidate in enumerate(candidates, 1):
            st.markdown("**Evidence {} · AI score: {}/5 · Confidence: {:.0%} · Pages: {}–{}**".format(
                candidate_index, candidate.get("raw_score", "—"), float(candidate.get("confidence", 0)),
                candidate.get("page_start", "—"), candidate.get("page_end", "—")
            ))
            st.write(candidate.get("evidence_quote") or "No evidence quote returned.")
            if candidate.get("rationale") and candidate.get("rationale") != "-":
                st.caption("AI rationale: {}".format(candidate["rationale"]))
            st.markdown("**Source passage**")
            st.code(candidate.get("chunk_text", ""), language=None)
