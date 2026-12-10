# Company Intelligence Dashboard

Standalone non-Streamlit dashboard for `master_company_db`, `jev_final_result_v1`, and `qwen3.5_v1`.

Run from the repository root:

```bash
./.venv/bin/python client_dashboard/server.py
```

Then open http://localhost:8080 for the overview. The landing page summarizes live company and initiative data; use **Explore AI initiatives** to open the searchable dashboard at `/initiatives.html`. Selecting a company or initiative opens its detail and evidence view.

The server reads `DATABASE_URL` from the repository `.env` and keeps the company identity anchored to `master_company_db.company_name`.

Company and initiative detail rows are cached in memory for five minutes after first access, so revisiting a selection avoids another database request. API responses are also saved locally under `~/.cache/cis_finance_dashboard`; expired saved responses display immediately while Neon refreshes them in the background. Database connections are short-lived to avoid reusing stale Neon connections.
