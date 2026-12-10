"""Exercise the public CLI, secret isolation and repeat-run safety in build/."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[3]
BUILD = ROOT / "build/test"
BUILD.mkdir(parents=True, exist_ok=True)
TOOL = ROOT / "tool/network/configure_server.py"


def run(target, *options):
    return subprocess.run([sys.executable, str(TOOL), "--output", str(target),
                           "--public-host", "game.example.com", "--public-ip", "192.0.2.10",
                           *options], capture_output=True, text=True, timeout=10)


with tempfile.TemporaryDirectory(prefix="config-", dir=BUILD) as temporary:
    base = Path(temporary)
    target = base / "persistent"
    result = run(target, "--bind-ip", "10.0.0.10", "--wss-port", "8443", "--signal-port", "28809")
    assert result.returncode == 0, result.stderr
    gateway = json.loads((target / "gateway.json").read_text())
    turn = json.loads((target / "turn-credentials.json").read_text())
    web = json.loads((target / "web-config.json").read_text())
    address = (target / "server-address.txt").read_text().strip()
    coturn = (target / "turnserver.conf").read_text()
    assert gateway["expires"] == 0 and "expires" not in web
    assert address == web["signaling_url"] == "wss://game.example.com:8443/ws/" + gateway["token"]
    assert gateway["signal_port"] == 28809 and "SIGNAL_PORT=28809" in (target / "signaling.env").read_text()
    assert "external-ip=192.0.2.10/10.0.0.10" in coturn
    assert "static-auth-secret=" + turn["secret"] in coturn
    assert len(turn["secret"]) >= 32 and len(gateway["token"]) >= 32 and turn["secret"] != gateway["token"]
    assert "use-auth-secret" in coturn and "denied-peer-ip=192.168.0.0-192.168.255.255" in coturn
    assert "denied-peer-ip=192.0.2.10" not in coturn, "Two relay-only players must be able to use the same public TURN IP"
    assert "denied-peer-ip=::ffff:0:0-::ffff:ffff:ffff" in coturn
    assert "max-bps=200000" in coturn and "allowed-peer-ip=" not in coturn
    relayed = base / "authority"
    assert run(relayed, "--public-ip", "1.2.3.4", "--bind-ip", "10.0.0.10",
               "--turn-allocation-bytes-per-second", "40000").returncode == 0
    rules = (relayed / "turnserver.conf").read_text().splitlines()
    assert [r for r in rules if r.startswith("allowed-peer-ip=")] == ["allowed-peer-ip=1.2.3.4"]
    assert "denied-peer-ip=::" in rules and "denied-peer-ip=10.0.0.0-10.255.255.255" in rules
    assert "max-bps=40000" in rules and "bps-capacity=1000000" in rules
    assert turn["urls"][-1] == "turns:game.example.com:5349?transport=tcp"
    for secret in (turn["secret"], gateway["token"]):
        assert secret not in result.stdout + result.stderr, "CLI must not leak credentials into logs"
    assert turn["secret"] not in json.dumps(web) + address
    snapshot = {path.name: path.read_bytes() for path in target.iterdir()}
    assert run(target).returncode != 0
    assert snapshot == {path.name: path.read_bytes() for path in target.iterdir()}, "Rerun must preserve all files"
    if os.name != "nt":
        assert target.stat().st_mode & 0o777 == 0o700
        assert all(path.stat().st_mode & 0o777 == 0o600 for path in target.iterdir())
    expiring = base / "expiring"
    assert run(expiring, "--entry-days", "7").returncode == 0
    limited = json.loads((expiring / "web-config.json").read_text())
    assert abs(limited["expires"] - (time.time() + 7 * 86400)) < 5
    assert limited["expires"] == json.loads((expiring / "gateway.json").read_text())["expires"]
    assert ":443" not in limited["signaling_url"]
    assert limited["signaling_url"] != address
    invalid_options = [
        ("--public-host", "wss://game.example.com/ws/token"), ("--public-host", "host\nno-auth"),
        ("--public-host", "x;touch"), ("--public-host", "999.0.0.1"),
        ("--public-ip", "0.0.0.0"), ("--bind-ip", "127.0.0.1"),
        ("--certificate", "/tmp/a\nno-auth"), ("--private-key", "relative.pem"),
        ("--entry-days", "-1"), ("--wss-port", "65536"), ("--signal-port", "443"),
        ("--relay-min", "49224"), ("--relay-min", "443"), ("--relay-max", "49161"),
        ("--max-clients", "65"), ("--max-clients-per-ip", "32"),
    ]
    for index, options in enumerate(invalid_options):
        destination = base / str(index)
        assert run(destination, *options).returncode != 0, options
        assert not destination.exists(), "Invalid options must not create partial config"
print("SERVER_CONFIG_PASS: stable/persistent and expiring links, NAT/ports, secret isolation, validation, safe reruns")
