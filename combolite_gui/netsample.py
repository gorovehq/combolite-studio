"""A sample network database with known effects, to try effect recipes on.

Four switches with four ports each report traffic and errors every minute for
eight hours. Most commands do nothing. PLANTED lists the ones that do, so tests
can check that the effects found are the effects put in.
"""
from __future__ import annotations

import random

from .effects import save_recipe

START = 1_767_225_600          # 2026-01-01 00:00:00 UTC
MINUTES = 480
DEVICES = ("core-sw1", "core-sw2", "edge-sw1", "edge-sw2")
PORTS = ("Gi0/1", "Gi0/2", "Gi0/3", "Gi0/4")
SURGE = (300, 330)             # minutes when traffic rises everywhere, whatever was typed

# (minute, device, port, command, metric, what it does)
PLANTED = (
    (120, "core-sw1", "Gi0/1", "shutdown", "traffic_mbps", "stops all traffic"),
    (145, "core-sw1", "Gi0/1", "no shutdown", "traffic_mbps", "traffic returns, but only to 70%"),
    (200, "edge-sw1", "Gi0/3", "duplex half", "errors", "about 45 errors a minute"),
    (260, "edge-sw1", "Gi0/3", "no duplex half", "errors", "errors stop"),
    (380, "core-sw2", "Gi0/2", "service-policy input limit-60", "traffic_mbps", "traffic falls by 40%"),
)
HARMLESS = ("description uplink", "logging event link-status", "snmp trap link-status", "spanning-tree portfast",
            "cdp enable", "load-interval 60")
SHOW = ("show interfaces", "show running-config", "show logging", "show mac address-table")
USERS = ("operator1", "operator2", "automation")

RECIPE = {
    "kind": "effect_recipe", "version": 1, "title": "Command effects",
    "commands": {"store": "commands", "time": "ts", "text": "command", "match": ["device", "port"],
                 "session": "session_id", "undo_prefix": "no ", "harmless": ["show "]},
    "sessions": {"store": "sessions", "id": "id", "label": "user"},
    "metrics": {"store": "port_metrics", "time": "ts", "name": "metric", "value": "value"},
    "effect": {"before_s": 1800, "after_s": 1800, "period_s": 60, "aggregate": "mean"},
    "swarm": {"color_by": "strength", "fade": 0.25, "pin": 3, "show_commands": True},
    "timeline": {"before_s": 1800, "after_s": 3600, "period_s": 60, "aggregate": "mean"},
}


def sample_rows(seed=7):
    """{table: rows} of the sample, the same for the same seed."""
    rng = random.Random(seed)
    level = {(d, p): rng.uniform(120, 600) for d in DEVICES for p in PORTS}
    metrics = []
    for m in range(MINUTES):
        for (d, p), base in level.items():
            traffic, errors = base * (1 + rng.gauss(0, 0.04)), float(rng.random() < 0.15)
            if SURGE[0] <= m < SURGE[1]:
                traffic *= 1.5
            if (d, p) == ("core-sw1", "Gi0/1"):
                traffic *= 0.0 if 120 <= m < 145 else (0.7 if m >= 145 else 1.0)
            elif (d, p) == ("edge-sw1", "Gi0/3") and 200 <= m < 260:
                errors = max(0.0, round(rng.gauss(45, 8)))
            elif (d, p) == ("core-sw2", "Gi0/2") and m >= 380:
                traffic *= 0.6
            for name, v in (("traffic_mbps", round(traffic, 2)), ("errors", errors)):
                metrics.append(dict(id=len(metrics) + 1, ts=START + 60 * m, device=d, port=p, metric=name, value=v))

    plan = [(m, d, p, text) for m, d, p, text, _, _ in PLANTED]
    # A harmless command as the surge starts: it must not be blamed for it
    plan.append((SURGE[0], "edge-sw2", "Gi0/2", "description surge test"))
    busy = {(d, p) for _, d, p, *_ in PLANTED} | {("edge-sw2", "Gi0/2")}
    quiet = [(d, p) for d in DEVICES for p in PORTS if (d, p) not in busy]
    for i, (d, p) in enumerate(quiet):
        plan.append((45 + 37 * i % 390, d, p, HARMLESS[i % len(HARMLESS)]))
    for _ in range(14):
        plan.append((rng.randrange(40, MINUTES - 40), rng.choice(DEVICES), rng.choice(PORTS), rng.choice(SHOW)))
    plan.sort()

    sessions, commands, logs, current = [], [], [], {}
    for m, d, p, text in plan:
        s = current.get(d)
        if s is None or m - s["_last"] > 45:
            s = dict(id=len(sessions) + 1, device=d, user=rng.choice(USERS), login_ts=START + 60 * m - 90, _last=m)
            sessions.append(s)
            current[d] = s
            logs.append((s["login_ts"], d, f"login {s['user']}"))
        s["_last"] = m
        commands.append(dict(id=len(commands) + 1, ts=START + 60 * m, session_id=s["id"], device=d, port=p, command=text))
        if text in ("shutdown", "no shutdown"):
            logs.append((START + 60 * m + 1, d, f"{p} changed state to {'up' if text[:2] == 'no' else 'down'}"))
    for s in sessions:
        s["logout_ts"] = START + 60 * s.pop("_last") + 120
        logs.append((s["logout_ts"], s["device"], f"logout {s['user']}"))
    logs = [dict(id=i, ts=t, device=d, message=msg) for i, (t, d, msg) in enumerate(sorted(logs), 1)]
    devices = [dict(id=i, name=d, ports=len(PORTS)) for i, d in enumerate(DEVICES, 1)]
    return {"devices": devices, "sessions": sessions, "commands": commands, "logs": logs, "port_metrics": metrics}


TABLES = {
    "devices": [("id", "INTEGER"), ("name", "TEXT"), ("ports", "INTEGER")],
    "sessions": [("id", "INTEGER"), ("device", "TEXT"), ("user", "TEXT"), ("login_ts", "INTEGER"), ("logout_ts", "INTEGER")],
    "commands": [("id", "INTEGER"), ("ts", "INTEGER"), ("session_id", "INTEGER"), ("device", "TEXT"), ("port", "TEXT"),
                 ("command", "TEXT")],
    "logs": [("id", "INTEGER"), ("ts", "INTEGER"), ("device", "TEXT"), ("message", "TEXT")],
    "port_metrics": [("id", "INTEGER"), ("ts", "INTEGER"), ("device", "TEXT"), ("port", "TEXT"), ("metric", "TEXT"),
                     ("value", "REAL")],
}


def build(backend) -> str:
    """Fills the open, empty database. -> the stored recipe's document id"""
    rows = sample_rows()
    for name, cols in TABLES.items():
        backend.create_table(name, [(c, t, True, c == "id") for c, t in cols])
        backend.table_insert_many(name, rows[name])
    return save_recipe(backend, RECIPE)
