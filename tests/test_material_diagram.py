"""The host keeps diagram job IDs separate from sentence IDs and never proxies writes."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_channel_diagrams import set_home
from test_materials import studio


@pytest.fixture(autouse=True)
def before_the_switch(monkeypatch):
    """図解サービスを枠で表示する形。切り替えた後も、以前の回と、印を戻した時に使う。"""
    set_home(monkeypatch, "zukai")


def test_diagram_entry_is_scoped_and_creates_no_sentence_project(studio):
    client, _, root = studio
    page = client.get('/materials?channel=russia')
    assert 'name="studio_mode" value="normal" checked' in page.text
    assert 'name="studio_mode" value="diagram"' in page.text
    assert 'href="/materials/diagram/history"' in page.text
    assert 'href="/materials/diagram?channel=economy"' in client.get('/materials?channel=economy').text
    assert '図解モード' in client.get('/?channel_id=roshia').text
    before = list(root.rglob('*'))
    for path in ('', '/history', '/jobs/20260924_120000', '/jobs/20261214_143545_daa55e?photo=full',
                 '?retry=20260924_120000', '?card=Ab3dE6gH'):
        page = client.get('/materials/diagram' + path)
        assert page.status_code == 200
        assert 'data-src="https://zukai.apprendre.jp/materials/diagram' + path + '"' in page.text
        assert "frame-ancestors 'none'" in page.headers['Content-Security-Policy']
        assert "no-store" in page.headers['Cache-Control']
    assert before == list(root.rglob('*'))


def test_requires_both_existing_access_and_known_routes(studio):
    client, _, _ = studio
    page = client.get('/materials/diagram?origin=https://other.invalid&src=secret-data')
    assert 'secret-data' not in page.text and 'other.invalid' not in page.text
    assert client.get('/materials/diagram?card=not-valid').status_code == 400
    assert client.get('/materials/diagram?retry=../invalid').status_code == 400
    assert client.get('/materials/diagram/jobs/bad.id').status_code == 404
    assert client.post('/materials/diagram').status_code == 405
    with client.session_transaction() as s:
        s.clear()
    for view in ('', '/history', '/jobs/20261214_123456_ab12cd'):
        assert client.get('/materials/diagram' + view).status_code == 302


def test_old_diagrams_still_open_after_the_switch(studio, monkeypatch):
    """切り替えた後も、以前に図解スタジオで作った回は、同じ枠と同じリンクで開ける。おかしな番号は、入口を移した後も断る。"""
    client, _, root = studio
    set_home(monkeypatch, "materials")
    before = list(root.rglob('*'))
    for path in ('/history', '/history?card=Ab3dE6gH', '/jobs/20261214_143545_daa55e?photo=full', '?retry=20260924_120000'):
        page = client.get('/materials/diagram' + path)
        assert page.status_code == 200, path
        assert 'data-src="https://zukai.apprendre.jp/materials/diagram' + path + '"' in page.text
    for path in ('?card=not-valid', '?retry=../invalid'):
        assert client.get('/materials/diagram' + path, follow_redirects=True).status_code in (400, 409), path
    moved = client.get('/materials/diagram?origin=https://other.invalid&src=secret-data')
    assert moved.status_code == 302 and moved.location == '/materials/diagram?channel=russia'
    assert before == list(root.rglob('*'))
