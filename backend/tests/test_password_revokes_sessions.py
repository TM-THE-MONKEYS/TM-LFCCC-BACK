"""Trocar a senha derruba sessões abertas; comando reset-password da CLI."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt
import pytest
from sqlalchemy.orm import sessionmaker

from app import cli
from app.core.config import settings
from app.core.security import token_issued_before_password_change, verify_password
from app.models.user import User

BASE = "/api/v1/users"
ME = "/api/v1/auth/me"
LOGIN = "/api/v1/auth/login"


def _old_token(user: User, *, seconds_ago: int = 30) -> dict[str, str]:
    """Token válido emitido no passado (antes da troca de senha feita no teste)."""
    issued = datetime.now(UTC) - timedelta(seconds=seconds_ago)
    payload = {
        "sub": user.id,
        "iat": issued,
        "exp": datetime.now(UTC) + timedelta(hours=1),
        "jti": "t",
        "type": "access",
    }
    token = jwt.encode(payload, settings.jwt_secret_value, algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


# ── regra de comparação ──────────────────────────────────────────────────────


def test_rule_never_changed_keeps_token():
    assert token_issued_before_password_change(1_000, None) is False


def test_rule_older_token_is_revoked_and_same_second_is_kept():
    changed = datetime(2026, 12, 17, 12, 0, 0, 700_000, tzinfo=UTC)
    second = int(changed.timestamp())
    assert token_issued_before_password_change(second - 1, changed) is True
    assert token_issued_before_password_change(second, changed) is False
    assert token_issued_before_password_change(second + 5, changed) is False


def test_rule_naive_datetime_is_treated_as_utc():
    changed = datetime(2026, 12, 17, 12, 0, 0)
    aware = changed.replace(tzinfo=UTC)
    assert token_issued_before_password_change(int(aware.timestamp()) - 1, changed) is True


def test_rule_missing_iat_is_revoked_once_password_changed():
    assert token_issued_before_password_change(None, datetime.now(UTC)) is True


# ── API ──────────────────────────────────────────────────────────────────────


def test_admin_reset_revokes_target_sessions(client, admin_headers, operator_user):
    old = _old_token(operator_user)
    assert client.get(ME, headers=old).status_code == 200

    r = client.post(
        f"{BASE}/{operator_user.id}/password",
        json={"newPassword": "nova-senha-caixa-1"},
        headers=admin_headers,
    )
    assert r.status_code == 200

    revoked = client.get(ME, headers=old)
    assert revoked.status_code == 401
    assert "senha foi alterada" in revoked.text
    # Login com a senha nova funciona e o token novo vale.
    login = client.post(
        LOGIN, json={"email": operator_user.email, "password": "nova-senha-caixa-1"}
    )
    token = login.json()["data"]["accessToken"]
    assert client.get(ME, headers={"Authorization": f"Bearer {token}"}).status_code == 200


def test_admin_reset_keeps_admin_session(client, admin_user, operator_user):
    admin_old = _old_token(admin_user)
    r = client.post(
        f"{BASE}/{operator_user.id}/password",
        json={"newPassword": "nova-senha-caixa-1"},
        headers=admin_old,
    )
    assert r.status_code == 200
    assert client.get(ME, headers=admin_old).status_code == 200


def test_own_change_revokes_other_devices_and_relogin_works(client, operator_user):
    other_device = _old_token(operator_user)
    this_device = _old_token(operator_user, seconds_ago=20)
    r = client.post(
        f"{BASE}/me/password",
        json={"currentPassword": "operator-secret-123", "newPassword": "minha-nova-senha-1"},
        headers=this_device,
    )
    assert r.status_code == 200
    assert client.get(ME, headers=other_device).status_code == 401
    assert client.get(ME, headers=this_device).status_code == 401

    login = client.post(
        LOGIN, json={"email": operator_user.email, "password": "minha-nova-senha-1"}
    )
    assert login.status_code == 200
    token = login.json()["data"]["accessToken"]
    assert client.get(ME, headers={"Authorization": f"Bearer {token}"}).status_code == 200


def test_user_that_never_changed_password_keeps_old_tokens(client, operator_user):
    assert client.get(ME, headers=_old_token(operator_user, seconds_ago=3600)).status_code == 200


# ── CLI reset-password ───────────────────────────────────────────────────────


@pytest.fixture
def cli_session(engine, monkeypatch):
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(cli, "SessionLocal", factory)
    return factory


def _answers(monkeypatch, *values: str) -> None:
    it = iter(values)
    monkeypatch.setattr(cli.getpass, "getpass", lambda _prompt="": next(it))


def test_cli_reset_password_updates_hash_and_revokes(cli_session, monkeypatch, admin_user, capsys):
    _answers(monkeypatch, "senha-nova-admin-1", "senha-nova-admin-1")
    cli.main(["reset-password", "--email", admin_user.email.upper()])

    with cli_session() as db:
        user = db.get(User, admin_user.id)
        assert user is not None
        assert verify_password("senha-nova-admin-1", user.password_hash)
        assert user.password_changed_at is not None
    out = capsys.readouterr().out
    assert "Senha redefinida" in out
    assert "senha-nova-admin-1" not in out


def test_cli_reset_password_unknown_email(cli_session, monkeypatch):
    _answers(monkeypatch, "x", "x")
    with pytest.raises(SystemExit) as exc:
        cli.main(["reset-password", "--email", "ninguem@vitrine.local"])
    assert exc.value.code == 1


def test_cli_reset_password_mismatch(cli_session, monkeypatch, admin_user):
    _answers(monkeypatch, "senha-nova-admin-1", "outra-senha-diferente")
    with pytest.raises(SystemExit):
        cli.main(["reset-password", "--email", admin_user.email])


def test_cli_reset_password_too_short(cli_session, monkeypatch, admin_user):
    _answers(monkeypatch, "curta", "curta")
    with pytest.raises(SystemExit):
        cli.main(["reset-password", "--email", admin_user.email])


def test_cli_reset_password_too_long(cli_session, monkeypatch, admin_user):
    long_pwd = "ç" * 40  # 80 bytes
    _answers(monkeypatch, long_pwd, long_pwd)
    with pytest.raises(SystemExit):
        cli.main(["reset-password", "--email", admin_user.email])


def test_cli_reset_password_warns_inactive(cli_session, monkeypatch, operator_user, capsys):
    # Fecha a sessão: no Postgres, uma transação aberta trava o drop_all do teardown.
    with cli_session() as db:
        user = db.get(User, operator_user.id)
        assert user is not None
        user.is_active = False
        db.commit()
    _answers(monkeypatch, "senha-nova-op-1", "senha-nova-op-1")
    cli.main(["reset-password", "--email", operator_user.email])
    assert "DESATIVADA" in capsys.readouterr().out
