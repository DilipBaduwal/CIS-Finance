# Company Intelligence Dashboard

Standalone non-Streamlit dashboard for `master_company_db`, `jev_final_result_v1`, and `qwen3.5_v1`.

## Run locally

Run from the repository root:

```bash
./.venv/bin/python client_dashboard/server.py
```

Then open http://localhost:8080 for the overview. The landing page summarizes live company and initiative data; use **Explore AI initiatives** to open the searchable dashboard at `/initiatives.html`. Selecting a company or initiative opens its detail and evidence view.

Set `DATABASE_URL` in the environment or in the repository-root `.env` file. The server prefers the environment variable and uses `.env` as a local-development fallback. Set `GROQ_API_KEY` in the environment or `client_dashboard/.env` to enable executive summaries. Do not commit either `.env` file.

## "AI Advisor" consultant page

`/click-here.html` takes a company name and annual revenue (₹ crore) and compares the company with every company in `master_company_db` whose five-year average income (`l5y_avg_income`) is at most 10% above that figure, using the selected JEV or Qwen results. Areas are ordered by how many of those companies use them, and nothing is said about what the entered company lacks, because many companies publish no report. Counts and order work without Groq. Company facts come only from the database (including source report excerpts); implementation advice in the chat uses the model's general expertise. The consultant uses `GROQ_CONSULTANT_MODEL` (default `openai/gpt-oss-120b`, falling back to `openai/gpt-oss-20b` when limited). When the database does not cover a typed question and `TAVILY_API_KEY` is set (environment, `client_dashboard/.env` or the repository `.env`), the question's subject is searched on the web with Tavily, without the entered company name, and the pages used are linked. Questions about investment or cost never use the model for figures: they quote amounts stated in annual reports of Indian companies that implemented it, otherwise say the company does not mention one and search the web for that company. Vendor price estimates are not shown; when nothing is published about the company, the answer says no information was found. The per-area suggestions and the question box need `GROQ_API_KEY`, are limited to 15 AI calls a minute per server process, and are AI-written, so check them against the cited records.

If the company name is in `master_company_db` (typing suggests names; `/api/consultant/companies` lists them), its revenue is filled in and the page opens a report built from that company's own initiatives (Annual report 2025-2026): counts, stages, areas and source links. Areas it already runs in operation are labelled "Build on your strength" and ranked after fresh opportunities.

## Deploy this dashboard on Render

The repository-root `render.yaml` defines a Free Render Blueprint whose service root is this directory. In Render, choose **New > Blueprint** and connect this repository. Render will prompt you for the `DATABASE_URL` and `GROQ_API_KEY` values.

To configure a Web Service manually instead, use:

- **Root Directory:** `client_dashboard`
- **Build Command:** `pip install -r requirements.txt`
- **Start Command:** `HOST=0.0.0.0 python server.py`
- **Health Check Path:** `/`

Render supplies `PORT` automatically. Add these values under the service's **Environment** settings:

- `DATABASE_URL` — the Neon connection string
- `GROQ_API_KEY` — needed for executive summaries
- `GROQ_MODEL` — optional; defaults to `openai/gpt-oss-20b`

Keep the connection string and API key in Render's environment settings; do not upload `.env` files. Neon remains the source of truth for dashboard data. The local response cache under `~/.cache/cis_finance_dashboard` is only an optimization and may be cleared when the service restarts. Render's Free web services sleep after inactivity, so use a paid instance if you need consistently fast first visits.

The dashboard is public by default, and `/api/executive-summary` does not require user authentication or enforce an application-level rate limit. Add access control or rate limiting before a broad public launch if you need to protect Groq usage.

Company and initiative detail rows are cached in memory for five minutes after first access. Database connections are short-lived to avoid reusing stale Neon connections.
