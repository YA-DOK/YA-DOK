"""No network or live database: exercise actual route/service logic with a fake session."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.routes import admin_case_library, cases
from app.core.database import get_db
from app.core.security import get_current_user
from app.models.case import CaseVersion, ClinicalCase
from app.schemas.case_blueprint import CaseBlueprintV32, publication_issues
from app.schemas.case_blueprint_v4 import CaseBlueprintV40
from app.services.blueprint_versions import draft_publication_issues, validate_blueprint
from app.services.case_import import import_case_draft
from app.services.case_lifecycle import PublicationBlocked, publish_case_version

FIXTURES = Path(__file__).parent / 'fixtures'


def v4():
    d = json.loads((FIXTURES / 'blueprint_v4_synthetic.json').read_text(encoding='utf-8'))
    d['case_id'] = 'SYN-V4-INTEGRATION'
    d['meta'].update(review_status='draft', reviewed_by=None, anonymized=False)
    d['patient']['age'].update(value=0.3, unit='months', precision='as_recorded')
    d['patient']['age']['evidence'][0]['excerpt'] = '0.3'
    d['patient']['age']['evidence'][1]['excerpt'] = 'Months'
    return d


def v32():
    return {
        'schema_version': '3.2', 'case_id': 'SYN-V4-INTEGRATION', 'meta': {},
        'patient': {'age_months': 2},
        'persona': {'respondent_role': 'caregiver', 'speech_language': 'en'},
        'history_items': [], 'exam_items': [], 'investigations': [], 'imaging': [],
        'ground_truth': {'final_diagnosis': {}, 'difficulty_factors': {}, 'debrief': {}},
    }


class FakeSession:
    def __init__(self, role='admin'):
        self.case = None
        self.versions = []
        self.role = role
        self.commits = 0
        self.rollbacks = 0

    def scalar(self, stmt):
        model = stmt.column_descriptions[0]['entity']
        if model is ClinicalCase:
            return self.case
        if model is CaseVersion:
            # For publishing, choose by requested version number. For import choose latest.
            if stmt._limit_clause is not None:
                return self.versions[-1] if self.versions else None
            params = stmt.compile().params
            n = params.get('version_number_1')
            return next((v for v in self.versions if v.version_number == n), None)
        raise AssertionError('Unexpected database query')

    def scalars(self, stmt):
        model = stmt.column_descriptions[0]['entity']
        if model is CaseVersion:
            return SimpleNamespace(all=lambda: list(reversed(self.versions)))
        return SimpleNamespace(all=list)

    def add(self, obj):
        obj.id = uuid4()
        if isinstance(obj, ClinicalCase):
            self.case = obj
        else:
            self.versions.append(obj)

    def flush(self):
        pass

    def get(self, model, uid):
        return SimpleNamespace(role=self.role)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def client(db):
    app = FastAPI()
    app.include_router(cases.router, prefix='/api/v1')
    app.include_router(admin_case_library.router, prefix='/api/v1')
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: {'id': str(uuid4())}
    return TestClient(app)


PATH = '/api/v1/admin/cases/import-v4'


def test_native_version_dispatch_and_fractional_age():
    old = validate_blueprint(v32())
    new = validate_blueprint(v4())
    assert isinstance(old, CaseBlueprintV32) and isinstance(new, CaseBlueprintV40)
    assert old.patient.age_months == 2
    assert new.patient.age.value == 0.3 and new.patient.age.unit == 'months'
    assert draft_publication_issues(old) == publication_issues(old)
    assert draft_publication_issues(new)[0] == 'v4 publication and runtime integration disabled'


@pytest.mark.parametrize(('payload', 'error'), [
    (None, TypeError), ([], TypeError),
    ({'schema_version': '5.0'}, ValueError), ({'schema_version': 4}, ValueError),
])
def test_unknown_version_rejected(payload, error):
    with pytest.raises(error):
        validate_blueprint(payload)


def test_no_downgrade_and_invalid_evidence():
    p = v4()
    with pytest.raises(ValidationError):
        CaseBlueprintV32.model_validate(p)
    p['patient']['age']['evidence'][0]['source_ref_id'] = 'nonexistent'
    with pytest.raises(ValidationError):
        validate_blueprint(p)


def test_import_v4_persists_native_data_and_is_idempotent():
    db = FakeSession()
    bp = validate_blueprint(v4())
    result = import_case_draft(db, bp)
    assert result.version_number == 1 and result.status == 'draft' and not result.unchanged
    stored = db.versions[0]
    assert stored.blueprint == bp.model_dump(mode='json')
    assert stored.published_at is None and db.case.published_version_number is None
    assert import_case_draft(db, bp).unchanged
    assert len(db.versions) == 1


def test_preserve_old_published_pointer_and_version():
    db = FakeSession()
    import_case_draft(db, validate_blueprint(v32()))
    old = db.versions[0]
    old.published_at = datetime.now(UTC)
    db.case.published_version_number = 1
    old_payload = old.blueprint.copy()
    assert import_case_draft(db, validate_blueprint(v4())).version_number == 2
    assert db.case.published_version_number == 1
    assert old.blueprint == old_payload and old.published_at is not None
    assert db.versions[1].published_at is None


@pytest.mark.parametrize('changes', [{'review_status': 'approved'}, {'review_status': 'reviewed'}, {'reviewed_by': 'forged'}])
def test_import_refuses_approval_metadata(changes):
    p = v4()
    p['meta'].update(changes)
    db = FakeSession()
    with pytest.raises(ValueError):
        import_case_draft(db, validate_blueprint(p))
    assert not db.versions
    response = client(db).post(PATH, json=p)
    assert response.status_code == 422 and response.json() == {'detail': 'Invalid v4 draft blueprint'}
    assert db.commits == 0


def test_null_case_id_rejected_for_storage():
    p = v4()
    p['case_id'] = None
    db = FakeSession()
    assert client(db).post(PATH, json=p).status_code == 422
    assert db.case is None


def test_case_id_database_length():
    p = v4()
    p['case_id'] = 'A' * 121
    assert client(FakeSession()).post(PATH, json=p).status_code == 422


def test_api_admin_only_and_safe_response():
    db = FakeSession(role='student')
    assert client(db).post(PATH, json=v4()).status_code == 403
    assert db.case is None
    db.role = 'admin'
    c = client(db)
    result = c.post(PATH, json=v4())
    assert result.status_code == 201, result.text
    assert set(result.json()) == {'case_id', 'version_number', 'status', 'unchanged', 'publication_blocker_count'}
    assert result.json()['publication_blocker_count'] > 0
    assert c.post(PATH, json=v4()).json()['unchanged'] is True
    assert db.commits == 2 and len(db.versions) == 1


def test_separate_api_versions_and_safe_invalid_payload():
    db = FakeSession()
    c = client(db)
    assert c.post(PATH, json=v32()).status_code == 422
    invalid = c.post(PATH, json=['private-clinical-marker'])
    assert invalid.status_code == 422
    assert invalid.json() == {'detail': 'Invalid v4 draft blueprint'}
    old = c.post('/api/v1/admin/cases/import', json=v32())
    assert old.status_code == 201, old.text
    bad = v4()
    bad['patient']['age']['value'] = 'private-clinical-marker'
    r = c.post(PATH, json=bad)
    assert r.status_code == 422 and 'private-clinical-marker' not in r.text
    assert len(db.versions) == 1


def test_admin_catalog_distinguishes_both_versions():
    db = FakeSession()
    c = client(db)
    assert c.post('/api/v1/admin/cases/import', json=v32()).status_code == 201
    assert c.post(PATH, json=v4()).status_code == 201
    r = c.get('/api/v1/admin/cases/SYN-V4-INTEGRATION')
    assert r.status_code == 200, r.text
    new, old = r.json()['versions']
    assert (new['schema_version'], old['schema_version']) == ('4.0', '3.2')
    assert new['review_status'] == 'draft' and new['publication_blocker_count'] > 0
    assert not new['is_published'] and not new['has_clinical_approval']
    assert 'ground_truth' not in r.json() and 'blueprint' not in r.json()


def test_existing_publish_gate_blocks_native_v4():
    db = FakeSession()
    import_case_draft(db, validate_blueprint(v4()))
    with pytest.raises(PublicationBlocked):
        publish_case_version(db, db.case.case_code, 1)
    assert db.case.published_version_number is None and db.versions[0].published_at is None
