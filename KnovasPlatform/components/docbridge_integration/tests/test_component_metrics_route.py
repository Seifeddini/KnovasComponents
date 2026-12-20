"""SS-1718: the signed components (BB-01) as Prometheus metrics at /metrics/components."""
import datetime as dt
import os
import sys

import pytest
from flask import Flask

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from builder import signed_metrics  # noqa: E402
from web_interface import component_metrics_routes as routes  # noqa: E402

NOW = dt.datetime(2026, 12, 20, 15, 0, tzinfo=dt.timezone.utc)
ROW = {"id": "x", "name": "bexio-invoice-sync", "state": "active", "flow": "in", "requests": 12, "errors": 2,
       "bytes": 4096, "last_seen_at": (NOW - dt.timedelta(minutes=3)).isoformat(),
       "hops": [{"direction": "in", "peer": "bexio", "requests": 12, "bytes": 4096, "last_seen_at": None},
                {"direction": "out", "peer": "C:/Akten/Vertrag.pdf", "requests": 1, "bytes": 1, "last_seen_at": None}],
       "calls": []}


class Store:
    def list(self, tenant):
        assert tenant == "tenant-1"
        return [dict(ROW)]


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("BUILDER_SIGNED_COMPONENTS", "true")
    app = Flask(__name__)
    app.secret_key = "t"
    app.register_blueprint(routes.create_component_metrics_blueprint(Store, lambda: "tenant-1", clock=lambda: NOW))
    return app.test_client()


def test_off_without_token(client, monkeypatch):
    monkeypatch.delenv(routes.TOKEN_ENV, raising=False)
    assert client.get(routes.PATH).status_code == 404


def test_wrong_or_missing_token_is_401(client, monkeypatch):
    monkeypatch.setenv(routes.TOKEN_ENV, "s3cret")
    assert client.get(routes.PATH).status_code == 401
    assert client.get(routes.PATH, headers={"Authorization": "Bearer nope"}).status_code == 401


def test_serves_uniform_component_metrics(client, monkeypatch):
    monkeypatch.setenv(routes.TOKEN_ENV, "s3cret")
    r = client.get(routes.PATH, headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 200 and r.headers["Content-Type"].startswith("text/plain; version=0.0.4")
    text = r.get_data(as_text=True)
    assert 'knovas_component_items_total{component="bexio-invoice-sync",direction="in",outcome="ok"} 10' in text
    assert 'knovas_component_items_total{component="bexio-invoice-sync",direction="in",outcome="failed"} 2' in text
    assert 'knovas_component_hop_items_total{component="bexio-invoice-sync",direction="in",peer="bexio"} 12' in text
    assert 'knovas_component_state{component="bexio-invoice-sync",state="live"} 1' in text
    assert "knovas_component_last_seen_timestamp_seconds" in text
    # A peer that is not a short key (a path) never becomes a label.
    assert "Vertrag" not in text and "Akten" not in text


def test_flag_off_serves_no_rows(client, monkeypatch):
    monkeypatch.setenv(routes.TOKEN_ENV, "s3cret")
    monkeypatch.setenv("BUILDER_SIGNED_COMPONENTS", "false")
    text = client.get(routes.PATH, headers={"Authorization": "Bearer s3cret"}).get_data(as_text=True)
    assert "bexio" not in text and "# TYPE knovas_component_items_total counter" in text


def test_render_parses_with_prometheus_client():
    parser = pytest.importorskip("prometheus_client.parser")
    rows = [{**ROW, "state": "live"}]
    families = {f.name: f for f in parser.text_string_to_metric_families(signed_metrics.render(rows))}
    assert families["knovas_component_items"].type == "counter"
