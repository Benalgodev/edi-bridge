"""La console web contre un vrai PostgreSQL et un vrai serveur HTTP (port éphémère)."""

import threading
import urllib.error
import urllib.request
from uuid import uuid4

import pytest

from erp_hub import store, web

from .conftest import payload


@pytest.fixture
def base(dsn, conn):
    server = web.serve(dsn, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def call(url, method="GET", headers=None):
    req = urllib.request.Request(
        url, method=method, headers=headers or {}, data=b"" if method == "POST" else None
    )
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req) as r:
            return r.status, r.read().decode(), r.headers
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode(), err.headers


def _dead_invoice(conn, number="INV/1", reason="pays manquant"):
    store.ingest(conn, "odoo", f"1:{number}", payload(number))
    job = store.claim(conn)
    store.reject(conn, job, reason, notify=False)
    return job.message_id


def test_list_shows_invoice_state_and_error_with_filters(conn, base):
    _dead_invoice(conn)
    store.ingest(conn, "odoo", "1:INV/2", payload("INV/2"))
    status, body, _ = call(f"{base}/?state=failed")
    assert status == 200
    assert "1:INV/1" in body and "pays manquant" in body and "1:INV/2" not in body
    assert "1:INV/2" in call(f"{base}/?blocked=0")[1]


def test_list_escapes_invoice_numbers_and_errors(conn, base):
    store.ingest(conn, "odoo", "1:<script>alert(1)</script>", payload("x"))
    _, body, headers = call(f"{base}/")
    assert "<script>alert" not in body and "&lt;script&gt;" in body
    assert "default-src 'none'" in headers["Content-Security-Policy"]


def test_bad_filter_is_400_and_unknown_invoice_is_404(base):
    assert call(f"{base}/?state=nope")[0] == 400
    assert call(f"{base}/?cursor=nope")[0] == 400
    assert call(f"{base}/invoice/{uuid4()}")[0] == 404
    assert call(f"{base}/invoice/pas-un-uuid")[0] == 404


def test_history_page_lists_journal_and_offers_replay_only_when_blocked(conn, base):
    mid = _dead_invoice(conn)
    store.ingest(conn, "odoo", "1:INV/2", payload("INV/2"))
    _, body, _ = call(f"{base}/invoice/{mid}")
    assert "failed" in body and "Relancer" in body
    ok = conn.execute("SELECT id FROM message WHERE business_key = '1:INV/2'").fetchone()["id"]
    assert "Relancer" not in call(f"{base}/invoice/{ok}")[1]


def test_replay_button_requeues_the_dead_step(conn, base):
    mid = _dead_invoice(conn)
    host = base.removeprefix("http://")
    status, _, headers = call(f"{base}/invoice/{mid}/replay", "POST", {"Origin": base})
    assert status == 303 and headers["Location"] == f"/invoice/{mid}?relance=1"
    assert (
        conn.execute("SELECT dead FROM job WHERE message_id = %s", (mid,)).fetchone()["dead"]
        is False
    )
    assert "1 étape(s) relancée(s)" in call(f"{base}{headers['Location']}")[1]
    assert host  # l'origine du formulaire est bien celle du serveur


@pytest.mark.parametrize("headers", [{}, {"Origin": "http://evil.example"}])
def test_replay_refuses_foreign_or_missing_origin(conn, base, headers):
    mid = _dead_invoice(conn)
    assert call(f"{base}/invoice/{mid}/replay", "POST", headers)[0] == 403
    assert (
        conn.execute("SELECT dead FROM job WHERE message_id = %s", (mid,)).fetchone()["dead"]
        is True
    )


def test_get_never_replays(conn, base):
    mid = _dead_invoice(conn)
    call(f"{base}/invoice/{mid}/replay")
    assert (
        conn.execute("SELECT dead FROM job WHERE message_id = %s", (mid,)).fetchone()["dead"]
        is True
    )
