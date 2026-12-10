# Company Intelligence Dashboard

Standalone non-Streamlit dashboard for `master_company_db`, `jev_final_result_v1`, and `qwen3.5_v1`.

## Run locally

Run from the repository root:

```bash
./.venv/bin/python client_dashboard/server.py
```

Then open http://localhost:8080 for the overview. The landing page summarizes live company and initiative data; use **Explore AI initiatives** to open the searchable dashboard at `/initiatives.html`. Selecting a company or initiative opens its detail and evidence view.

Set `DATABASE_URL` in the environment or in the repository-root `.env` file. The server prefers the environment variable and uses `.env` as a local-development fallback. Set `GROQ_API_KEY` in the environment or `client_dashboard/.env` to enable executive summaries. Do not commit either `.env` file.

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
