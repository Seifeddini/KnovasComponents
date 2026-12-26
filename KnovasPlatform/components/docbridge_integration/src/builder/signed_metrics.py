"""The signed components (BB-01) as Prometheus metrics: the same names as every Knovas component (SS-1718,
``knovas_component_*``), so one dashboard shows the connector and Carl's components side by side.

Counters come from the totals the Platform already keeps per component and per hop (``builder_signed_component``,
``builder_signed_hop``); nothing new is stored. Labels are the component's name and its peers, both short keys
(``builder.signed.KEY``): never a path, a document name or a person (GI-DATA-02/04).
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Iterable, Mapping

from builder import signed

_HELP = {
    "knovas_component_items_total": ("counter", "Calls a component reported, by outcome."),
    "knovas_component_bytes_total": ("counter", "Bytes a component reported moving."),
    "knovas_component_hop_items_total": ("counter", "Calls per source (in) or target (out) a component named."),
    "knovas_component_hop_bytes_total": ("counter", "Bytes per source (in) or target (out) a component named."),
    "knovas_component_last_seen_timestamp_seconds": ("gauge", "When a component last reported a call (Unix time)."),
    "knovas_component_state": ("gauge", "1 for the component's state now: pending, registered, live, quiet, revoked."),
}


def _label(value: Any) -> str:
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _labels(pairs: Mapping[str, Any]) -> str:
    return "{" + ",".join(f'{k}="{_label(v)}"' for k, v in pairs.items()) + "}"


def _seconds(moment: Any) -> float | None:
    if not moment:
        return None
    try:
        when = dt.datetime.fromisoformat(str(moment))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    return when.timestamp()


def render(components: Iterable[Mapping[str, Any]]) -> str:
    """Prometheus text format 0.0.4 for the rows of ``builder.signed.overview``."""
    lines: dict[str, list[str]] = {name: [] for name in _HELP}
    for c in components:
        name = str(c.get("name") or "")
        if not signed.KEY.fullmatch(name):
            continue
        base = {"component": name, "direction": c.get("flow") or "in"}
        requests, errors = int(c.get("requests") or 0), int(c.get("errors") or 0)
        lines["knovas_component_items_total"] += [
            f"knovas_component_items_total{_labels({**base, 'outcome': 'ok'})} {max(requests - errors, 0)}",
            f"knovas_component_items_total{_labels({**base, 'outcome': 'failed'})} {errors}"]
        lines["knovas_component_bytes_total"].append(
            f"knovas_component_bytes_total{_labels(base)} {int(c.get('bytes') or 0)}")
        for hop in c.get("hops") or ():
            peer = str(hop.get("peer") or "")
            if not signed.KEY.fullmatch(peer):
                continue
            hop_labels = _labels({"component": name, "direction": hop.get("direction"), "peer": peer})
            lines["knovas_component_hop_items_total"].append(
                f"knovas_component_hop_items_total{hop_labels} {int(hop.get('requests') or 0)}")
            lines["knovas_component_hop_bytes_total"].append(
                f"knovas_component_hop_bytes_total{hop_labels} {int(hop.get('bytes') or 0)}")
        seen = _seconds(c.get("last_seen_at"))
        if seen is not None:
            lines["knovas_component_last_seen_timestamp_seconds"].append(
                f"knovas_component_last_seen_timestamp_seconds{_labels({'component': name})} {seen:.3f}")
        for state in signed.STATES:
            lines["knovas_component_state"].append(
                f"knovas_component_state{_labels({'component': name, 'state': state})} "
                f"{1 if c.get('state') == state else 0}")
    out = []
    for metric, (kind, text) in _HELP.items():
        out += [f"# HELP {metric} {text}", f"# TYPE {metric} {kind}", *lines[metric]]
    return "\n".join(out) + "\n"
