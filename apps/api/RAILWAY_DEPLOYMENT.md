# Railway preview deployment

This API service is deployed from this directory on Railway.

- Runtime: `uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}`
- Health check: `/api/health`
- Database: isolated Railway Postgres service via `DATABASE_URL`
- Apify execution master switch remains disabled by default.
