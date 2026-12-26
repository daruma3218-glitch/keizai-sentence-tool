"""素材の入口専用スクリプトだけを配信し、ログイン・担当制限を変えない。"""
from test_channel_access import URL, STAFF, appmod, studio


def test_served_as_static_after_normal_access(studio):
    path = "/studio-entry-recovery.js"
    for result in (studio(path), studio(path, who=STAFF)):
        assert result.status_code == 200
        assert "javascript" in result.content_type
        assert b"self.addEventListener('fetch'" in result.data
        assert result.cache_control.no_cache or result.cache_control.no_store
    assert appmod.app.test_client().get(path, base_url=URL).status_code in (401, 403)
    assert studio("/studio-entry-recovery.js/extra").status_code == 404
    assert studio(path, method="POST").status_code == 405
    assert studio("/static/studio_status.js").status_code == 200


def test_entrances_load_the_same_registration(studio):
    for path in ("/", "/materials"):
        response = studio(path, who=STAFF)
        assert response.status_code == 200
        assert response.data.count(b"register('/studio-entry-recovery.js'") == 1
