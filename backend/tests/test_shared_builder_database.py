"""No database network or paid model calls: shared mode must be explicit."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import make_url

from app.core import database
from app.services import builder_database as boundary
from app.services import case_builder_demo as service

URL = "postgresql+psycopg://example:fake@aws-0-eu-west-1.pooler.supabase.com:5432/postgres"


@pytest.fixture
def shared(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("YA_DOK_CASE_BUILDER_LOCAL", "1")
    monkeypatch.setenv("YA_DOK_CASE_BUILDER_SHARED", "1")
    monkeypatch.setattr(boundary.settings, "database_url", URL)
    return make_url(URL)


def test_shared_requires_exact_runtime_url(shared, monkeypatch):
    assert boundary.shared_url_allowed(shared)
    assert not boundary.shared_url_allowed(shared.set(username="different"))
    assert not boundary.shared_url_allowed(shared.set(host="example.invalid"))
    assert not boundary.shared_url_allowed(shared.set(port=6543))
    assert not boundary.shared_url_allowed(shared.set(query={"host": "elsewhere"}))
    monkeypatch.setenv("YA_DOK_CASE_BUILDER_SHARED", "0")
    assert not boundary.shared_url_allowed(shared)


def test_shared_disabled_in_production(shared, monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    assert not boundary.builder_url_allowed(shared)


def test_shared_uses_main_engine_without_disposal(shared, monkeypatch):
    engine = Mock()
    engine.url = shared
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(service, "create_engine", lambda *a, **kw: pytest.fail("Second engine not allowed"))
    verify = Mock()
    monkeypatch.setattr(service, "verify_database", verify)
    outcome = {"status": "blocked_for_publication", "case_count": 1,
               "extraction_calls": 0, "verification_calls": 0}
    draft = SimpleNamespace(blueprint=SimpleNamespace(case_id="synthetic-test"))
    monkeypatch.setattr(service, "build_demo", lambda *a: (outcome, [draft]))
    monkeypatch.setattr(service, "summarize_demo", lambda *a: [])
    persist = Mock(return_value=[{"status": "quarantined"}])
    monkeypatch.setattr(service, "persist", persist)
    result = service.run_demo(service.DEMO.read_bytes(), "fake", shared=True)
    assert result["stored"] and not result["publication_allowed"]
    verify.assert_called_once_with(engine, shared=True)
    persist.assert_called_once_with(engine, [draft], shared=True)
    engine.dispose.assert_not_called()


def test_shared_refuses_explicit_other_url(shared, monkeypatch):
    monkeypatch.setattr(database, "engine", SimpleNamespace(url=shared))
    with pytest.raises(ValueError, match="runtime engine"):
        service.run_demo(service.DEMO.read_bytes(), "fake", URL, shared=True)
