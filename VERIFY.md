# Verify this project

This page is for recruiters, hiring managers and interviewers. It shows, in about five minutes and without
installing anything, that StarTill is real, that it runs, and that it is maintained by
[balamurugangethub](https://github.com/balamurugangethub) (Bala velmurugan).

Every claim below links to something you can open and check yourself.

## The 5-minute check

| # | What to check | How | What you should see |
|---|---|---|---|
| 1 | The app is live | Open **https://retail-sales-dashboard-sigma.vercel.app** and click **Try with sample data** on the sign-in page | A working dashboard with KPIs and charts. The demo account is temporary and deleted after 24 hours, so no sign-up is needed |
| 2 | It works with any data, not only its own | In the demo, open **Explore**, upload any CSV or Excel file (or pick a sample) | Column types detected, a data quality score, charts and a forecast |
| 3 | SQL is real and safe | Open **SQL** in the demo and run `SELECT store, SUM(revenue_cents) / 100.0 AS sales FROM sales GROUP BY store` | A result table. Try `DELETE FROM sales`: it is refused, because the workbench is read-only |
| 4 | The tests pass | Open the [Tests workflow](https://github.com/balamurugangethub/retail-sales-dashboard/actions/workflows/tests.yml) | Green runs on `main`. The suite has 230+ pytest tests, including the attacks from the security review (SQL injection, SSRF, sign-in bypass and more) |
| 5 | The data pipeline runs every day on its own | Open the [Cloud pipeline workflow](https://github.com/balamurugangethub/retail-sales-dashboard/actions/workflows/cloud-pipeline.yml) | A scheduled run every morning (06:15 UTC) for months: land files, load the warehouse, run dbt, check freshness |
| 6 | The warehouse is modelled properly | Open the [data catalog](https://balamurugangethub.github.io/retail-sales-dashboard/) (dbt docs, rebuilt by the pipeline) | Star schemas (`fct_sales`, `fct_online_sales` and their dimensions), column descriptions, tests and a lineage graph |
| 7 | The work was built up over time | Open the [commit history](https://github.com/balamurugangethub/retail-sales-dashboard/commits/main) and the [closed pull requests](https://github.com/balamurugangethub/retail-sales-dashboard/pulls?q=is%3Apr+is%3Aclosed) | 100+ commits and 40+ merged pull requests since October 2026, each feature in its own PR |

## Run it yourself (optional, about 3 minutes)

Needs Python 3.10 or newer.

```bash
git clone https://github.com/balamurugangethub/retail-sales-dashboard.git
cd retail-sales-dashboard
pip install -r requirements-dev.txt
python -m pytest -q      # expect 230+ passed
python app.py            # then open http://127.0.0.1:5000
```

The warehouse pipeline (DuckDB, dbt and Airflow in Docker) has its own steps in
[warehouse/README.md](warehouse/README.md).

## Where each skill lives in the code

| Skill | Proof in the repo |
|---|---|
| Batch pipeline and orchestration | `warehouse/run.py`, `warehouse/cloud_run.py`, `warehouse/airflow/`, [.github/workflows/cloud-pipeline.yml](.github/workflows/cloud-pipeline.yml) |
| Data modelling (dbt) | `warehouse/dbt/` models and their tests |
| Data quality and validation | `quality.py`, `warehouse/validate.py` (bad files are quarantined and an alert is sent) |
| Real-world data | `warehouse/online_retail.py` (UCI Online Retail II, about 1 million real invoice lines) |
| Observability | `warehouse/observe.py` (run history, step timings, source freshness) |
| Web app and API | `app.py`, `queries.py`, `forecast.py`, `static/` |
| Security | [docs/SECURITY-REVIEW.md](docs/SECURITY-REVIEW.md), `tests/test_security.py`, `ratelimit.py` |
| Testing and CI | `tests/`, [.github/workflows/](.github/workflows/) (tests, pylint, warehouse build, daily pipeline) |

## Questions an interviewer could ask

These are good ways to check that the candidate understands the project, not only that it exists:

- Why one SQLite database per account, and how is it kept on a host with no permanent disk?
- How does the pipeline stay safe to re-run on the same day (idempotent loads)?
- What happens when a store sends a broken file?
- How does the SQL workbench stop writes and long-running queries?
- Why DuckDB and MotherDuck instead of a paid cloud warehouse?
- What would have to change to handle 100 times more data? (see "100x scale" in the [README](README.md))

## Contact

GitHub: [@balamurugangethub](https://github.com/balamurugangethub). The live demo and the pipeline are on free
plans, so the first page load can take a few seconds while the server wakes up.
