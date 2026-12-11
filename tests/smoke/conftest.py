"""--base-url for the live smoke tests. pytest reads a new option only from a conftest, never from a test module."""


def pytest_addoption(parser):
    parser.addoption("--base-url", default=None, help="Base URL for live smoke tests")
