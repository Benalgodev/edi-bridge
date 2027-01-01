"""Commandes ORDERS dans la file : états, refus, reprise. PostgreSQL réel, Odoo simulé par une
fonction (la vraie création de devis est testée contre Odoo dans tests/e2e)."""

import copy
from pathlib import Path

import psycopg
import pytest

from erp_hub import cli, store
from erp_hub.connectors import edifact_orders, odoo_orders
from erp_hub.connectors.platform import PlatformClient
from erp_hub.errors import PermanentError, TransientError
from erp_hub.pipeline import Pipeline, work_once

from .test_pipeline import drain, history, states

SAMPLE = Path(__file__).parent.parent / "samples" / "orders_d96a_fictif.edi"


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch):
    monkeypatch.setattr(store, "BACKOFF_BASE", 0.001)


@pytest.fixture
def flow():
    # Pas de plateforme : une commande n'en a pas besoin. Un client Odoo factice suffit.
    return Pipeline(PlatformClient("http://127.0.0.1:9"), odoo=object(), poll_delay=0)  # type: ignore[arg-type]


@pytest.fixture
def sample():
    ((key, payload),) = edifact_orders.parse(edifact_orders.decode(SAMPLE.read_bytes()))
    return key, payload


def fake_odoo(monkeypatch, behaviour):
    calls = []

    def create(client, order):
        calls.append(order)
        return behaviour(order)

    monkeypatch.setattr(odoo_orders, "create_order", create)
    return calls


def test_order_becomes_a_quote_and_ends_there(conn, flow, sample, monkeypatch):
    calls = fake_odoo(monkeypatch, lambda o: (42, True))
    key, payload = sample
    assert store.ingest(conn, edifact_orders.SOURCE, key, payload) == "created"
    drain(conn, flow)
    assert states(conn) == {key: "quoted"}
    assert conn.execute("SELECT external_id FROM message").fetchone()["external_id"] == "42"
    assert history(conn) == ["received", "quoted"]  # ni « mapped » ni dépôt à une plateforme
    assert conn.execute("SELECT count(*) AS n FROM job").fetchone()["n"] == 0
    assert [o.number for o in calls] == [payload["number"]]
    assert store.ingest(conn, edifact_orders.SOURCE, key, payload) == "duplicate"


def test_refused_order_stops_without_retry_then_replays_after_the_fix(
    conn, flow, sample, monkeypatch
):
    def refuse(order):
        raise PermanentError("0 client avec la référence 3000000000021")

    calls = fake_odoo(monkeypatch, refuse)
    key, payload = sample
    store.ingest(conn, edifact_orders.SOURCE, key, payload)
    drain(conn, flow)
    assert states(conn) == {key: "failed"}
    assert len(calls) == 1, "un refus métier n'est pas réessayé"
    assert history(conn)[:2] == ["received", "failed"]
    job = conn.execute("SELECT step, dead FROM job WHERE step = 'quote'").fetchone()
    assert job == {"step": "quote", "dead": True}

    calls.clear()
    monkeypatch.setattr(odoo_orders, "create_order", lambda c, o: (7, True))  # client créé
    message_id = conn.execute("SELECT id FROM message").fetchone()["id"]
    assert store.replay(conn, message_id) == 1
    drain(conn, flow)
    assert states(conn) == {key: "quoted"}


def test_odoo_down_is_retried_not_refused(conn, flow, sample, monkeypatch):
    attempts = []

    def flaky(order):
        attempts.append(1)
        if len(attempts) < 3:
            raise TransientError("Odoo injoignable")
        return 9, True

    fake_odoo(monkeypatch, flaky)
    key, payload = sample
    store.ingest(conn, edifact_orders.SOURCE, key, payload)
    drain(conn, flow)
    assert states(conn) == {key: "quoted"}
    assert history(conn).count("retry") == 2


def test_missing_odoo_client_keeps_the_order_waiting(conn, sample):
    key, payload = sample
    store.ingest(conn, edifact_orders.SOURCE, key, payload)
    blind = Pipeline(PlatformClient("http://127.0.0.1:9"), odoo=None)
    assert work_once(conn, blind)
    assert states(conn) == {key: "received"}
    assert history(conn) == ["received", "retry"]


def test_unreadable_order_never_reaches_odoo(conn, flow, sample, monkeypatch):
    calls = fake_odoo(monkeypatch, lambda o: (1, True))
    key, payload = sample
    bad = {**copy.deepcopy(payload), "function": "1"}  # BGM fonction « annulation »
    store.ingest(conn, edifact_orders.SOURCE, key, bad)
    drain(conn, flow)
    assert states(conn) == {key: "failed"}
    assert calls == []


def test_corrected_order_restarts_at_the_order_step(conn, flow, sample, monkeypatch):
    fake_odoo(monkeypatch, lambda o: (5, True))
    key, payload = sample
    bad = {**copy.deepcopy(payload), "function": "1"}
    store.ingest(conn, edifact_orders.SOURCE, key, bad)
    drain(conn, flow)
    assert store.ingest(conn, edifact_orders.SOURCE, key, payload) == "revised"
    assert conn.execute("SELECT step FROM job").fetchone()["step"] == "quote"
    drain(conn, flow)
    assert states(conn) == {key: "quoted"}


def test_a_quote_already_created_is_immutable(conn, flow, sample, monkeypatch):
    fake_odoo(monkeypatch, lambda o: (5, True))
    key, payload = sample
    store.ingest(conn, edifact_orders.SOURCE, key, payload)
    drain(conn, flow)
    changed = {**copy.deepcopy(payload), "currencies": []}
    assert store.ingest(conn, edifact_orders.SOURCE, key, changed) == "conflict"
    assert states(conn) == {key: "quoted"}


def test_cli_queues_the_sample_and_reports_a_broken_file(conn, sample, tmp_path, capsys):
    broken = tmp_path / "vide.edi"
    broken.write_text("pas du EDIFACT")
    code = cli._ingest_files(conn, [SAMPLE, broken], edifact_orders.SOURCE, cli._read_orders)
    out = capsys.readouterr()
    assert code == 1 and "refusé" in out.err and "created" in out.out
    assert conn.execute("SELECT step FROM job").fetchone()["step"] == "quote"
    assert cli._ingest_files(conn, [SAMPLE], edifact_orders.SOURCE, cli._read_orders) == 0
    assert "duplicate" in capsys.readouterr().out


def test_migration_upgrades_a_database_created_before_the_quoted_state(dsn):
    old = store.resources.files("erp_hub").joinpath("schema.sql").read_text(encoding="utf-8")
    start = old.index("-- Base déjà créée")
    old = old[:start] + old[old.index("-- Un job = la") :]  # schéma d'avant : sans l'ALTER
    old = old.replace(", 'quoted'", "")
    with store.connect(dsn) as c:
        c.execute(old.encode())
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute(
                "INSERT INTO message (source, business_key, payload, payload_hash, state)"
                " VALUES ('x', 'k', '{}', '\\x00', 'quoted')"
            )
        store.migrate(c)
        store.migrate(c)  # rejouable
        c.execute(
            "INSERT INTO message (source, business_key, payload, payload_hash, state)"
            " VALUES ('x', 'k', '{}', '\\x00', 'quoted')"
        )
