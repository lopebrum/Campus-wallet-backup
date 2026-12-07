"""Shared pytest setup for the live-stack integration tests."""


def pytest_configure(config):
    # botocore still calls datetime.utcnow(); hide that noise in demo output.
    config.addinivalue_line("filterwarnings", "ignore::DeprecationWarning:botocore.*")
