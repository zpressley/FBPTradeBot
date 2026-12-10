"""Team colours, theme and logo in Postgres (api_settings.py behind FBP_SETTINGS_DB; migration 0015).
Real connection to the local Postgres; every test rolls back (the `conn` fixture from tests/league).
"""

from __future__ import annotations

import base64
import contextlib

import pytest

from tests.api.conftest import AUTH
from tests.league.conftest import conn, db_url  # noqa: F401  (fixtures)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
COLORS = {"primary": "#0c2340", "secondary": "#FEB200", "accent1": None, "accent2": "", "accent3": "#ffffff"}


def as_team(team):
    return {**AUTH, "X-Manager-Team": team}


def data_url(raw, kind="png"):
    return f"data:image/{kind};base64," + base64.b64encode(raw).decode()


@pytest.fixture
def api(client, conn, monkeypatch):  # noqa: F811
    import fbp_db

    @contextlib.contextmanager
    def _connection():
        yield conn

    monkeypatch.setattr(fbp_db, "connection", _connection)
    monkeypatch.setenv("FBP_SETTINGS_DB", "1")
    return client


def test_flag_off_reads_answer_503_and_saves_keep_the_json_path(client, no_db, monkeypatch, tmp_path, health_mod):
    import api_settings

    monkeypatch.delenv("FBP_SETTINGS_DB", raising=False)
    assert client.get("/api/settings/teams").status_code == 503
    assert client.get("/api/settings/team-logo/WAR").status_code == 503
    assert client.post("/api/settings/team-logo", headers=as_team("WAR"), json={"image": None}).status_code == 503

    path, commits = tmp_path / "site_theme.json", []
    monkeypatch.setattr(api_settings, "SITE_THEME_PATH", str(path))
    monkeypatch.setattr(api_settings, "_commit_fn", lambda files, msg: commits.append(msg))
    r = client.post("/api/settings/site-theme", headers=as_team("WAR"), json={"theme": "pennant"})
    assert r.status_code == 200 and '"WAR": "pennant"' in path.read_text() and len(commits) == 1


def test_a_save_is_read_straight_back_with_no_commit(api, monkeypatch):
    import api_settings

    monkeypatch.setattr(api_settings, "_commit_fn", lambda *a: pytest.fail("the database path must not commit to git"))
    before = api.get("/api/settings/teams").json()
    assert len(before) == 12 and before["WAR"] == {"primary": None, "secondary": None, "accent1": None, "accent2": None,
                                                    "accent3": None, "site_theme": None, "logo_version": None}

    assert api.post("/api/settings/site-theme", headers=as_team("WAR"), json={"theme": "pennant-dark"}).status_code == 200
    assert api.post("/api/settings/team-colors", headers=as_team("WAR"), json=COLORS).status_code == 200
    war = api.get("/api/settings/teams").json()["WAR"]
    assert war == {"primary": "#0C2340", "secondary": "#FEB200", "accent1": None, "accent2": None, "accent3": "#FFFFFF",
                   "site_theme": "pennant-dark", "logo_version": None}
    assert api.get("/api/settings/teams").json()["WIZ"]["primary"] is None       # only his own team changed


def test_saves_need_a_team_and_valid_values(api):
    assert api.post("/api/settings/team-colors", headers=AUTH, json=COLORS).status_code == 401
    assert api.post("/api/settings/team-colors", headers=as_team("WAR"), json={**COLORS, "primary": "red"}).status_code == 400
    assert api.post("/api/settings/site-theme", headers=as_team("WAR"), json={"theme": "nope"}).status_code == 400


def test_logo_upload_serve_replace_and_remove(api):
    assert api.get("/api/settings/team-logo/WAR").status_code == 404
    r = api.post("/api/settings/team-logo", headers=as_team("WAR"), json={"image": data_url(PNG)})
    assert r.status_code == 200, r.text
    version = r.json()["logo_version"]
    assert version and api.get("/api/settings/teams").json()["WAR"]["logo_version"] == version

    img = api.get("/api/settings/team-logo/war")
    assert img.status_code == 200 and img.content == PNG and img.headers["content-type"] == "image/png"
    assert "immutable" in img.headers["cache-control"]
    assert api.get("/api/settings/team-logo/WIZ").status_code == 404

    assert api.post("/api/settings/team-logo", headers=as_team("WAR"), json={"image": None}).json()["logo_version"] is None
    assert api.get("/api/settings/team-logo/WAR").status_code == 404


def test_a_bad_logo_is_refused(api):
    post = lambda image: api.post("/api/settings/team-logo", headers=as_team("WAR"), json={"image": image}).status_code  # noqa: E731
    assert post("https://example.com/logo.png") == 400                          # not a data URL
    assert post(data_url(b"GIF89a" + b"\x00" * 20, "png")) == 400               # says PNG, is not
    assert post("data:image/svg+xml;base64,PHN2Zz4=") == 400                    # SVG can carry script
    assert post(data_url(b"\x89PNG\r\n\x1a\n" + b"\x00" * (300 * 1024))) == 413


def test_seeding_copies_the_json_files(conn, tmp_path):  # noqa: F811
    from league import team_settings

    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "team_colors.json").write_text(
        '{"WAR": {"primary": "#0c2340", "secondary": "#feb200", "accent1": "", "accent2": null, "accent3": "#FFFFFF"},'
        ' "GONE": {"primary": "#000000", "secondary": "#111111"}}')
    (tmp_path / "data" / "site_theme.json").write_text('{"WAR": "red-gold"}')
    done = team_settings.seed_from_json(conn, tmp_path)
    assert done == {"colors": 1, "themes": 1, "skipped": ["GONE"]}
    assert team_settings.all_teams(conn)["WAR"] == {"primary": "#0C2340", "secondary": "#FEB200", "accent1": None,
                                                     "accent2": None, "accent3": "#FFFFFF", "site_theme": "red-gold",
                                                     "logo_version": None}
