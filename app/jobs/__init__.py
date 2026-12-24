"""Background jobs: a PostgreSQL-backed queue, a scheduler and the worker that runs both.

See ``app.models.jobs`` for why this uses PostgreSQL rather than Redis/Celery.
"""
