import json
from pathlib import Path

import pytest


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def pytest_configure(config):
    config.addinivalue_line("markers", "sourcing: the test runs with server source finding switched on")


@pytest.fixture(autouse=True)
def sourcing_off_unless_marked(request, monkeypatch):
    """Existing tests keep the immediate rule-based question; sourcing tests opt in with @pytest.mark.sourcing."""
    if request.node.get_closest_marker("sourcing") is None:
        monkeypatch.setenv("LABFACTORY_SOURCING", "0")


@pytest.fixture(autouse=True)
def default_reviewer_mode(monkeypatch):
    monkeypatch.delenv("LABFACTORY_PUBLIC_REVIEW", raising=False)


@pytest.fixture
def uvvis_lab_dict():
    return json.loads((EXAMPLES / "uvvis-lab.json").read_text(encoding="utf-8"))


@pytest.fixture
def b12_experiment_dict():
    return json.loads((EXAMPLES / "b12-experiment.json").read_text(encoding="utf-8"))


@pytest.fixture
def store(tmp_path):
    from labfactory.store import Store

    with Store(tmp_path / "lf.db") as db:
        yield db


@pytest.fixture
def finish_drafts():
    """Complete queued drafts as a worker would; wraps tests/drafting.py (tests/ is not a package)."""
    from drafting import finish_drafts as finish

    return finish


@pytest.fixture
def no_spacing(monkeypatch):
    """For tests about attempts and queue order, not about the five-minute spacing between attempts."""
    from labfactory import source_drafter

    monkeypatch.setattr(source_drafter, "RETRY_AFTER", 0)
