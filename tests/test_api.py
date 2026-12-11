import importlib

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MINTFLOW_DATABASE_URL", f"sqlite:///{(tmp_path / 'api.db').as_posix()}")
    monkeypatch.setenv("MINTFLOW_STORAGE_DIR", str(tmp_path / "store"))
    from mintflow import config
    config.get_settings.cache_clear()
    import mintflow.api as api
    api = importlib.reload(api)
    yield TestClient(api.app), api
    config.get_settings.cache_clear()


def test_pages_and_label(client):
    tc, api = client
    from mintflow.db import session_scope
    from mintflow.models import Asset, Client, Shoot, Shot

    with session_scope(api.engine) as s:
        shoot = Shoot(client=Client(name="Cafe", slug="cafe"), label="Visit 1")
        asset = Asset(shoot=shoot, sha256="x" * 64, original_name="a.mp4", original_path="a.mp4")
        shot = Shot(asset=asset, start_s=0, end_s=2, sharpness=100, exposure=0.5, clipped=0,
                    shake=0.001, motion=0.04, score=0.8, usable=True, analyzer_version="t")
        s.add(shot)
        s.flush()
        shoot_id, shot_id = shoot.id, shot.id

    assert "Visit 1" in tc.get("/").text
    assert "a.mp4" in tc.get(f"/shoots/{shoot_id}").text
    r = tc.post(f"/shots/{shot_id}/label/keep")
    assert r.status_code == 200 and "keep" in r.text
    with session_scope(api.engine) as s:
        assert s.get(Shot, shot_id).editor_keep is True
    assert tc.post(f"/shots/{shot_id}/label/maybe").status_code == 400


def test_dashboard_refuses_other_hosts_and_cross_site_posts(client):
    tc, api = client
    from mintflow.db import session_scope
    from mintflow.models import Asset, Client, Shoot, Shot

    with session_scope(api.engine) as s:
        asset = Asset(shoot=Shoot(client=Client(name="Cafe", slug="cafe"), label="V"),
                      sha256="y" * 64, original_name="a.mp4", original_path="a.mp4")
        shot = Shot(asset=asset, start_s=0, end_s=2, sharpness=100, exposure=0.5, clipped=0,
                    shake=0.001, motion=0.04, score=0.8, usable=True, analyzer_version="t")
        s.add(shot)
        s.flush()
        shot_id = shot.id
    # DNS rebinding: a page on evil.example resolving to 127.0.0.1
    assert tc.get("/", headers={"host": "evil.example"}).status_code == 400
    # CSRF: another site posting a form to the dashboard
    evil = tc.post(f"/shots/{shot_id}/label/drop", headers={"origin": "https://evil.example"})
    assert evil.status_code == 403
    same = tc.post(f"/shots/{shot_id}/label/drop", headers={"origin": "http://testserver"})
    assert same.status_code == 200
    with session_scope(api.engine) as s:
        assert s.get(Shot, shot_id).editor_keep is False
    assert tc.post("/webhooks/whatsapp").status_code in (404, 405)  # lives on the public app
