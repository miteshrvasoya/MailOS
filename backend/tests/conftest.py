import os

# Settings are read at import time; provide dummies so tests need no .env / Postgres.
os.environ.setdefault("POSTGRES_SERVER", "x")
os.environ.setdefault("POSTGRES_USER", "x")
os.environ.setdefault("POSTGRES_PASSWORD", "x")
os.environ.setdefault("POSTGRES_DB", "x")
os.environ.setdefault("SQLALCHEMY_DATABASE_URI", "sqlite://")
os.environ.setdefault("MS_CLIENT_ID", "test-client")
os.environ.setdefault("MS_CLIENT_SECRET", "test-secret")
