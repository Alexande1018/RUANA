"""Pasarela: estado real del alta Connect y mensajes de vuelta de Stripe."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from core import db_manager as db_module
from core.services import pago_service


@pytest.fixture
def sqlite_db(tmp_path, monkeypatch):
    monkeypatch.setenv("RUANA_STRIPE_PAYMENTS_ENABLED", "1")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test")
    from core.settings import get_settings
    get_settings.cache_clear()
    monkeypatch.setattr(
        db_module,
        "get_settings",
        lambda: SimpleNamespace(
            postgres_configured=False,
            database_url="",
            public_app_url="http://localhost:5000",
            stripe_secret_key="sk_test_x",
            stripe_webhook_secret="whsec_test",
        ),
    )
    db = db_module.DBManager(str(tmp_path / "ruana.db"))
    conn = db._connect()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO aliados (codigo, nombre, email, stripe_account_id) VALUES (?, ?, ?, ?)",
        ("A1", "Uno", "a1@test.com", "acct_a1"),
    )
    cur.execute(
        "INSERT INTO aliados (codigo, nombre, email, stripe_account_id) VALUES (?, ?, ?, ?)",
        ("A2", "Dos", "a2@test.com", "acct_a2"),
    )
    cur.execute("INSERT INTO aliados (codigo, nombre, email) VALUES (?, ?, ?)", ("A3", "Tres", "a3@test.com"))
    conn.commit()
    conn.close()
    return db


def _cuenta(acct):
    if acct == "acct_a1":
        return {
            "id": acct, "charges_enabled": True, "payouts_enabled": True, "details_submitted": True,
            "requirements": {"currently_due": [], "past_due": [], "disabled_reason": None},
        }
    return {
        "id": acct, "charges_enabled": False, "payouts_enabled": False, "details_submitted": False,
        "requirements": {
            "currently_due": ["individual.id_number", "external_account"],
            "past_due": ["tos_acceptance.date"],
            "disabled_reason": "requirements.past_due",
        },
    }


@patch("core.services.pago_service.stripe_client.retrieve_account", side_effect=_cuenta)
def test_sync_devuelve_details_y_requisitos(_mock, sqlite_db):
    res = pago_service.sincronizar_estado_stripe_profesional(sqlite_db, "A2")
    assert res["status"] == "success"
    assert res["stripe_pago_listo"] is False
    assert res["stripe_details_submitted"] == 0
    assert res["stripe_disabled_reason"] == "requirements.past_due"
    assert res["stripe_requisitos_pendientes"] == [
        "external_account", "individual.id_number", "tos_acceptance.date",
    ]


@patch("core.services.pago_service.stripe_client.retrieve_account", side_effect=_cuenta)
def test_sync_todos_actualiza_flags_y_no_toca_sin_cuenta(mock_retrieve, sqlite_db):
    res = pago_service.sincronizar_estado_stripe_todos(sqlite_db)
    assert res["status"] == "success"
    assert res["total"] == 2
    assert res["listos"] == 1
    assert res["cambiados"] == 1
    assert {c.args[0] for c in mock_retrieve.call_args_list} == {"acct_a1", "acct_a2"}
    assert pago_service.profesional_stripe_listo(sqlite_db, "A1") is True
    assert pago_service.profesional_stripe_listo(sqlite_db, "A2") is False
    assert pago_service.profesional_stripe_listo(sqlite_db, "A3") is False


def test_cuenta_connect_nueva_lleva_descripcion_sin_web():
    from core import stripe_client

    fake = MagicMock()
    fake.Account.create.return_value = {"id": "acct_new"}
    with patch.object(stripe_client, "configure_stripe", return_value=fake):
        stripe_client.create_connect_account(email="x@test.com")
    params = fake.Account.create.call_args.kwargs
    assert params["type"] == "express"
    assert params["capabilities"] == {"transfers": {"requested": True}}
    assert "RUANA" in params["business_profile"]["product_description"]


def test_vuelta_de_stripe_no_dice_conectada_sin_comprobar():
    js = (
        Path(__file__).resolve().parents[1] / "web" / "static" / "js" / "aliado-stripe-pagos-module.js"
    ).read_text(encoding="utf-8")
    assert "Cuenta de pago conectada correctamente." not in js
    done = js[js.index("if (onboarding === 'done')"):js.index("let _estadoStripeRefrescado")]
    assert "data.stripe_pago_listo" in done
    assert "stripe_details_submitted" in done
    refresh = done[done.index("onboarding === 'refresh'"):]
    assert "iniciarOnboardingStripe()" in refresh
    assert "refrescarEstadoStripeSiPendiente," in js
    sync_js = (
        Path(__file__).resolve().parents[1] / "web" / "static" / "js" / "aliado-sync-module.js"
    ).read_text(encoding="utf-8")
    assert "refrescarEstadoStripeSiPendiente(host)" in sync_js


def test_referidos_cambios_admin_sincroniza_una_sola_vez():
    src = (
        Path(__file__).resolve().parents[1] / "web" / "blueprints" / "referidos_bp.py"
    ).read_text(encoding="utf-8")
    ini = src.index("def admin_referidos_cambios")
    cuerpo = src[ini:src.index("@referidos_bp.route", ini)]
    assert cuerpo.count("db.sincronizar_referidos_completo()") == 1
    assert cuerpo.count("sincronizar=False") == 3
