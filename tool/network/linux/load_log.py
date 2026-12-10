#!/usr/bin/env python3
"""Sample local Linux counters for multiplayer load tests, or report a time window."""
import argparse
import json
import math
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
import time


UTC = timezone.utc
LOG = Path("/var/log/wuwa-load")
ROOMS = Path("/run/wuwa-load-rooms/latest.json")
INTERVAL = 5
DAYS = 14


def default_interface():
    routes = []
    for line in Path("/proc/net/route").read_text().splitlines()[1:]:
        fields = line.split()
        if fields[1] == "00000000" and fields[7] == "00000000" and int(fields[3], 16) & 1:
            routes.append((int(fields[6]), fields[0]))
    return min(routes)[1] if routes else None


def nic_counters(interface):
    for line in Path("/proc/net/dev").read_text().splitlines()[2:]:
        name, values = line.split(":", 1)
        if name.strip() == interface:
            fields = list(map(int, values.split()))
            return dict(zip(("rx_bytes", "rx_packets", "rx_errors", "rx_drops",
                             "tx_bytes", "tx_packets", "tx_errors", "tx_drops"), fields[:4] + fields[8:12]))
    return {}


def turn_counters():
    try:
        result = subprocess.run(
            ["systemctl", "show", "wuwa-turn.service", "--property=InvocationID,ActiveState,IPIngressBytes,IPEgressBytes"],
            capture_output=True, text=True, check=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return None, None, {}
    fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    counters = {}
    for src, dst in (("IPIngressBytes", "turn_rx_bytes"), ("IPEgressBytes", "turn_tx_bytes")):
        value = fields.get(src, "")
        if value.isdecimal() and int(value) < 2**64 - 1:
            counters[dst] = int(value)
    return fields.get("ActiveState"), fields.get("InvocationID"), counters


def relay_ports(low, high):
    occupied = set()
    for table in (Path("/proc/net/udp"), Path("/proc/net/udp6")):
        if table.exists():
            for row in table.read_text().splitlines()[1:]:
                port = int(row.split()[1].rsplit(":", 1)[1], 16)
                if low <= port <= high:
                    occupied.add(port)
    return len(occupied)


def room_stats(now):
    try:
        stats = json.loads(ROOMS.read_text())
        if 0 <= now - stats["at"] < INTERVAL:
            return stats["connections"], stats["rooms"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None, None


def differences(current, previous):
    return {k: value - previous[k] for k, value in current.items() if k in previous and value >= previous[k]}


def rate(delta, key, seconds):
    return round(delta[key] * 8 / seconds / 1_000_000, 4) if key in delta and seconds > 0 else None


def record(low, high):
    previous_time = previous_iface = previous_turn = previous_cpu = last_date = None
    previous_net, previous_bytes = {}, {}
    summary = os.environ.get("WUWA_ADMISSION_LOAD")
    summary_failed = False
    while True:
        started = time.monotonic()
        now = datetime.now(UTC)
        interface = default_interface()
        net = nic_counters(interface)
        status, instance, counters = turn_counters()
        cpu = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
        total, idle = sum(cpu), cpu[3] + cpu[4]
        cpu_pct = None
        if previous_cpu and total > previous_cpu[0]:
            cpu_pct = round(100 * (1 - (idle - previous_cpu[1]) / (total - previous_cpu[0])), 1)
        mem = next(int(row.split()[1]) for row in Path("/proc/meminfo").read_text().splitlines() if row.startswith("MemAvailable:"))
        connections, rooms = room_stats(time.time())
        seconds = started - previous_time if previous_time is not None else 0
        delta = differences(net, previous_net) if interface == previous_iface else {}
        if status == "active" and instance and instance == previous_turn:
            delta.update(differences(counters, previous_bytes))
        row = {"at": now.isoformat(timespec="milliseconds"), "interval_s": round(seconds, 3),
               "interface": interface, "connections": connections, "rooms": rooms, "turn": status,
               "relay_ports": relay_ports(low, high), "cpu_pct": cpu_pct, "available_mib": mem // 1024,
               "nic_rx_mbps": rate(delta, "rx_bytes", seconds), "nic_tx_mbps": rate(delta, "tx_bytes", seconds),
               "turn_rx_mbps": rate(delta, "turn_rx_bytes", seconds), "turn_tx_mbps": rate(delta, "turn_tx_bytes", seconds),
               "delta": delta}
        if now.date() != last_date:
            for path in LOG.glob("load-????-??-??.jsonl"):
                try:
                    day = date.fromisoformat(path.stem[5:])
                except ValueError:
                    continue
                if day <= now.date() - timedelta(days=DAYS):
                    path.unlink(missing_ok=True)
            last_date = now.date()
        with (LOG / f"load-{now.date()}.jsonl").open("a", encoding="utf-8") as output:
            output.write(json.dumps(row, separators=(",", ":")) + "\n")
        if summary:
            target = Path(summary)
            temp = target.with_name(target.name + ".tmp")
            try:
                temp.write_text(json.dumps({"at": now.timestamp(), "turn": status, "relay_ports": row["relay_ports"],
                                            "nic_tx_mbps": row["nic_tx_mbps"]}), encoding="utf-8")
                temp.replace(target)
                summary_failed = False
            except OSError:
                if not summary_failed: print("Regional admission sample unavailable", file=sys.stderr, flush=True)
                summary_failed = True
        previous_time, previous_iface, previous_turn = started, interface, instance
        previous_net, previous_bytes, previous_cpu = net, counters, (total, idle)
        time.sleep(max(0, INTERVAL - (time.monotonic() - started)))


def parse_time(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise argparse.ArgumentTypeError("include a UTC offset, e.g. 2026-11-26T20:00+08:00")
    return stamp


def report(since, until):
    if since >= until:
        raise SystemExit("--since must precede --until")
    metrics = {key: [] for key in ("nic_rx_mbps", "nic_tx_mbps", "turn_rx_mbps", "turn_tx_mbps",
                                   "connections", "relay_ports", "cpu_pct")}
    totals = {}
    samples = missing = 0
    rooms = {}
    for path in sorted(LOG.glob("load-????-??-??.jsonl")):
        if not since.astimezone(UTC).date().isoformat() <= path.stem[5:] <= until.astimezone(UTC).date().isoformat():
            continue
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue  # The current file can have a write in progress.
                if not since <= datetime.fromisoformat(row["at"]) < until:
                    continue
                samples += 1
                missing += row["rooms"] is None
                for key, values in metrics.items():
                    if row[key] is not None:
                        values.append(row[key])
                for key, value in row["delta"].items():
                    totals[key] = totals.get(key, 0) + value
                for tag, info in (row["rooms"] or {}).items():
                    entry = rooms.setdefault(tag, {"first": row["at"], "peak_members": 0, "phases": []})
                    entry["last"] = row["at"]
                    entry["peak_members"] = max(entry["peak_members"], info["members"])
                    if info["phase"] not in entry["phases"]:
                        entry["phases"].append(info["phase"])
    summary = {"samples": samples, "since": since.isoformat(), "until": until.isoformat(), "rooms": rooms,
               "missing_room_samples": missing, "interval_totals": totals}
    for key, values in metrics.items():
        if values:
            values.sort()
            summary[key] = {"samples": len(values), "peak": values[-1], "p95": values[math.ceil(.95 * len(values)) - 1]}
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("record")
    query = commands.add_parser("report")
    query.add_argument("--since", type=parse_time)
    query.add_argument("--until", type=parse_time)
    args = parser.parse_args()
    if args.command == "record":
        record(int(os.environ.get("WUWA_RELAY_MIN", "49160")), int(os.environ.get("WUWA_RELAY_MAX", "49223")))
    else:
        until = args.until or datetime.now(UTC)
        report(args.since or until - timedelta(minutes=30), until)
