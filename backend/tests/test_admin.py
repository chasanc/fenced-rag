"""Admin auth without a database: pool-touching helpers are stubbed. DB flows are in test_admin_db.py."""

import json
import runpy
import shutil
import subprocess
from types import SimpleNamespace

import psycopg
import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient

from app import admin, api, limits

ORIGIN = "http://localhost:3000"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("IP_HASH_KEY", "test-key")
    monkeypatch.setenv("PUBLIC_UI_ORIGIN", ORIGIN)
    monkeypatch.delenv("VERCEL", raising=False)
    api.app.state.pool = SimpleNamespace()  # any use of it would raise
    return TestClient(api.app)


@pytest.fixture
def signed_in(monkeypatch):
    async def yes(request):
        return True

    monkeypatch.setattr(admin, "valid_session", yes)


def test_admin_routes_without_cookie_are_401_and_no_store(client):
    for method, path in [
        ("get", "/api/admin/stats"),
        ("get", "/api/admin/config"),
        ("post", "/api/admin/logout"),
        ("post", "/api/admin/logs/purge"),
    ]:
        r = getattr(client, method)(path, headers={"Origin": ORIGIN})
        assert r.status_code == 401, path
        assert r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("origin", [{"Origin": "https://evil.example"}, {}])
def test_post_with_foreign_or_missing_origin_is_403(client, signed_in, origin):
    r = client.post(
        "/api/admin/logs/purge", json={"days": 1, "dry_run": True}, headers=origin
    )
    assert r.status_code == 403


def test_get_does_not_need_an_origin(client, signed_in):
    assert client.get("/api/admin/config").status_code == 200


def test_config_never_shows_secrets(client, signed_in, monkeypatch):
    secrets = {
        "ANTHROPIC_API_KEY": "sk-ant-secret-1",
        "ADMIN_PASSWORD_HASH": "$argon2id$secret-2",
        "IP_HASH_KEY": "secret-3",
        "CRON_SECRET": "secret-4",
        "POSTGRES_PASSWORD": "secret-5",
        "APP_DB_PASSWORD": "secret-6",
        "DATABASE_URL": "postgresql://u:secret-7@h/db",
        "APP_DATABASE_URL": "postgresql://u:secret-8@h/db",
        "BACKEND_URL": "http://secret-9.internal",
    }
    for k, v in secrets.items():
        monkeypatch.setenv(k, v)
    r = client.get("/api/admin/config")
    assert r.status_code == 200
    assert r.json()["TOP_K"] == api.TOP_K and "LLM_MODEL" in r.json()
    assert not [v for v in secrets.values() if v in r.text]
    assert not [k for k in secrets if k in r.text]


def test_login_with_unset_hash_or_wrong_password_is_401(client, monkeypatch):
    async def hit(pool, key, window):
        return 1, 5

    monkeypatch.setattr(limits, "hit", hit)
    body = {"password": "x"}
    monkeypatch.delenv("ADMIN_PASSWORD_HASH", raising=False)
    assert (
        client.post(
            "/api/admin/login", json=body, headers={"Origin": ORIGIN}
        ).status_code
        == 401
    )
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", admin.ph.hash("right"))
    assert (
        client.post(
            "/api/admin/login", json=body, headers={"Origin": ORIGIN}
        ).status_code
        == 401
    )


def test_login_fails_closed_when_the_counter_store_errors(client, monkeypatch):
    async def broken(pool, key, window):
        raise psycopg.OperationalError("down")

    monkeypatch.setattr(limits, "hit", broken)
    r = client.post(
        "/api/admin/login", json={"password": "x"}, headers={"Origin": ORIGIN}
    )
    assert r.status_code == 503


def test_admin_hash_line_survives_compose_and_dotenv(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "s3cret pass")
    runpy.run_module("app.admin", run_name="__main__")
    line = capsys.readouterr().out.strip()
    assert line.startswith("ADMIN_PASSWORD_HASH='$argon2id$") and line.endswith("'")
    want = line[len("ADMIN_PASSWORD_HASH='") : -1]
    assert admin.ph.verify(want, "s3cret pass")

    env = tmp_path / "admin.env"
    env.write_text(line + "\n")
    assert dotenv_values(env)["ADMIN_PASSWORD_HASH"] == want  # python-dotenv

    if not shutil.which("docker"):
        pytest.skip("docker not installed; the compose half was not checked")
    (tmp_path / "compose.yml").write_text(
        "services:\n  backend:\n    image: alpine\n    env_file:\n      - admin.env\n"
    )
    out = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(tmp_path / "compose.yml"),
            "config",
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    shown = json.loads(out)["services"]["backend"]["environment"]["ADMIN_PASSWORD_HASH"]
    # `config` prints a literal $ as $$ (so its output can be fed back in); the container gets a single $.
    assert shown == want.replace("$", "$$")
