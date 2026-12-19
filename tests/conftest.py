"""Shared pytest setup for the live-stack integration tests."""
import sys
from pathlib import Path

# Lets tests import app.* (receipts, db) when run as plain `pytest`.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def pytest_configure(config):
    # botocore still calls datetime.utcnow(); hide that noise in demo output.
    config.addinivalue_line("filterwarnings", "ignore::DeprecationWarning:botocore.*")
