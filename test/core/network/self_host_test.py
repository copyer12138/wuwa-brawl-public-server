"""Optional real bundle -> Godot -> TLS gateway -> Node WebSocket smoke test.

Requires Godot, Node, tar and OpenSSL. Binds only loopback; a temporary local
certificate is explicitly trusted by the test process, never installed globally.
Does NOT run coturn or claim cross-network WebRTC/Toy validation.
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[3]
BUILD = ROOT / "build/test"
BUILD.mkdir(parents=True, exist_ok=True)
flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
cli = argparse.ArgumentParser(description=__doc__)
cli.add_argument("--godot", required=True)
cli.add_argument("--openssl", default="openssl")
cli.add_argument("--node", default="node")
args = cli.parse_args()


def execute(command, env=None):
    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=40, creationflags=flags)
    if result.returncode:
        # No config content, endpoint or credentials in failure output.
        raise AssertionError("Self-host subprocess failed: " + Path(command[0]).name)
    return result.stdout


def port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def wait_listener(process, number, tls=None):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError("Service exited before listening")
        try:
            with socket.create_connection(("127.0.0.1", number), timeout=.5) as connection:
                if tls:
                    with tls.wrap_socket(connection, server_hostname="127.0.0.1"):
                        pass
            return
        except (OSError, ssl.SSLError):
            time.sleep(.1)
    raise AssertionError("Loopback service startup timed out")


with tempfile.TemporaryDirectory(prefix="self-host-", dir=BUILD) as temporary:
    base = Path(temporary)
    result = json.loads(execute([args.node, "tool/network/build_signaling_bundle.mjs"]))
    archive = Path(result["archive"])
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == result["sha256"]
    runtime = base / "runtime"
    runtime.mkdir()
    execute(["tar", "-xzf", str(archive), "-C", str(runtime)])
    manifest = json.loads((runtime / "manifest.json").read_text())
    for name, digest in manifest["files"].items():
        assert hashlib.sha256((runtime / name).read_bytes()).hexdigest() == digest
    assert not (runtime / "private").exists() and not (runtime / ".git").exists()
    for needed in ("README.md", "doc/deployment.md", "tool/network/configure_server.py",
                   "tool/network/linux/systemd/wuwa-wss.service"):
        assert needed in manifest["files"]

    private = base / "private"
    execute([sys.executable, str(runtime / "tool/network/configure_server.py"), "--output", str(private),
             "--public-host", "game.example.com", "--public-ip", "192.0.2.10"])
    cert, key = private / "test-cert.pem", private / "test-key.pem"
    execute([args.openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
             "-keyout", str(key), "-out", str(cert), "-subj", "/CN=localhost",
             "-addext", "subjectAltName=IP:127.0.0.1"])
    signal_port, wss_port = port(), port()
    while signal_port == wss_port:
        wss_port = port()
    config_path = private / "gateway.json"
    config = json.loads(config_path.read_text())
    config.update(bind="127.0.0.1", port=wss_port, signal_port=signal_port,
                  certificate=str(cert), private_key=str(key))
    config_path.write_text(json.dumps(config), encoding="utf-8")
    web_path = private / "web-config.json"
    web_path.write_text(json.dumps({"signaling_url": f"wss://127.0.0.1:{wss_port}/ws/" + config["token"]}), encoding="utf-8")
    gateway = [sys.executable, str(runtime / "0-src/server/wss_gateway.py"), str(config_path)]
    assert "GATEWAY_CONFIG_OK" in execute(gateway + ["--check-config"])
    env = {**os.environ, "WUWA_TURN_CONFIG": str(private / "turn-credentials.json"), "NODE_EXTRA_CA_CERTS": str(cert)}
    processes = []
    with (BUILD / "self-host-services.log").open("w", encoding="utf-8") as log:
        try:
            signal = subprocess.Popen([args.godot, "--headless", "--path", str(runtime), "--log-file",
                                       str(BUILD / "self-host-engine.log"), "--script", "res://0-src/server/main.gd",
                                       "--", str(signal_port), "127.0.0.1"], env=env, stdout=log,
                                      stderr=subprocess.STDOUT, creationflags=flags)
            processes.append(signal)
            wait_listener(signal, signal_port)
            gate = subprocess.Popen(gateway, stdout=log, stderr=subprocess.STDOUT, creationflags=flags)
            processes.append(gate)
            wait_listener(gate, wss_port, ssl.create_default_context(cafile=str(cert)))
            result = execute([args.node, "test/web/signaling_wss_test.cjs", str(web_path), str(private / "turn-test.json")], env)
            assert "PUBLIC_WSS_PASS" in result
            secret = json.loads((private / "turn-credentials.json").read_text())["secret"]
            issued = json.loads((private / "turn-test.json").read_text())
            for ice in issued["iceServers"]:
                expected = base64.b64encode(hmac.new(secret.encode(), ice["username"].encode(), "sha1").digest()).decode()
                assert hmac.compare_digest(expected, ice["credential"])
        finally:
            for process in reversed(processes):
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
    logs = (BUILD / "self-host-services.log").read_text(encoding="utf-8")
    assert config["token"] not in logs and secret not in logs, "Server logs must not expose private configuration"
print("SELF_HOST_PASS: isolated archive hashes, generated config, real Godot, verified TLS/WSS, admission/HMAC and cleanup")
