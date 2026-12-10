"""Generate private self-host configuration; never install or start services.

Run with --help for deployment-specific ports and addresses. A fresh output
directory is required so a rerun cannot silently rotate an existing entry link.
"""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import sys
import time


def integer(low, high):
    def parse(value):
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError("expected an integer") from None
        if not low <= number <= high:
            raise argparse.ArgumentTypeError(f"expected {low}..{high}")
        return number
    return parse


def ipv4(value):
    try:
        address = ipaddress.IPv4Address(value)
    except ValueError:
        raise argparse.ArgumentTypeError("expected an IPv4 address") from None
    if address.is_unspecified or address.is_multicast or address.is_loopback or int(address) >= 0xF0000000:
        raise argparse.ArgumentTypeError("expected an assigned interface/public IPv4 address")
    return str(address)


def hostname(value):
    value = value.lower().rstrip(".")
    if len(value) > 253 or not value or any(
        not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in value.split(".")
    ):
        raise argparse.ArgumentTypeError("expected an ASCII domain or IPv4, without scheme, port or path")
    if re.fullmatch(r"[0-9.]+", value):
        return ipv4(value)
    return value


def linux_path(value):
    # Paths go into coturn config, not a shell. Keep one unambiguous line.
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", value) or ".." in value.split("/"):
        raise argparse.ArgumentTypeError("expected an absolute Linux path without whitespace or special characters")
    return value


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--output", type=Path, default=Path("private"), help="New private output directory (default: private)")
    result.add_argument("--public-host", type=hostname, required=True, help="Certificate hostname/IP, also used for TURN")
    result.add_argument("--public-ip", type=ipv4, required=True, help="Public IPv4; use --bind-ip when behind NAT")
    result.add_argument("--bind-ip", type=ipv4, help="IPv4 assigned to this server (default: public-ip)")
    result.add_argument("--certificate", type=linux_path, default="/etc/wuwa-brawl/tls/fullchain.pem")
    result.add_argument("--private-key", type=linux_path, default="/etc/wuwa-brawl/tls/privkey.pem")
    for name, default in (("wss-port", 443), ("signal-port", 28808), ("turn-port", 3478),
                          ("turn-tls-port", 5349), ("relay-min", 49160), ("relay-max", 49223)):
        result.add_argument("--" + name, type=integer(1, 65535), default=default)
    result.add_argument("--entry-days", type=integer(0, 3650), default=0, help="0: persistent entry (default); otherwise expires after N days")
    result.add_argument("--max-clients", type=integer(1, 64), default=16)
    result.add_argument("--max-clients-per-ip", type=integer(1, 64), default=8)
    result.add_argument("--turn-bytes-per-second", type=integer(1, 1000000000), default=1000000)
    result.add_argument("--turn-allocation-bytes-per-second", type=integer(1, 1000000000), default=200000,
                        help="Per-direction bandwidth limit per TURN allocation (default: 200000)")
    return result


def generate(args):
    ports = [args.wss_port, args.signal_port, args.turn_port, args.turn_tls_port]
    if len(set(ports)) != len(ports):
        raise ValueError("WSS, signaling and TURN listener ports must differ")
    if args.relay_min > args.relay_max or any(args.relay_min <= port <= args.relay_max for port in ports):
        raise ValueError("Relay range must be ordered and must not overlap listener ports")
    if args.max_clients_per_ip > args.max_clients:
        raise ValueError("Per-IP capacity cannot exceed total capacity")
    if args.relay_max - args.relay_min + 1 < args.max_clients * 2:
        raise ValueError("Reserve at least two relay ports per configured client")
    bind = args.bind_ip or args.public_ip
    token, secret = secrets.token_urlsafe(32), secrets.token_hex(32)
    expires = int(time.time()) + args.entry_days * 86400 if args.entry_days else 0
    authority = args.public_host + (f":{args.wss_port}" if args.wss_port != 443 else "")
    endpoint = "wss://" + authority + "/ws/" + token
    gateway = {"bind": bind, "port": args.wss_port, "signal_port": args.signal_port,
               "token": token, "expires": expires, "certificate": args.certificate,
               "private_key": args.private_key, "max_clients": args.max_clients,
               "max_clients_per_ip": args.max_clients_per_ip}
    turn = {"secret": secret, "urls": [
        f"turn:{args.public_host}:{args.turn_port}?transport=udp",
        f"turn:{args.public_host}:{args.turn_port}?transport=tcp",
        f"turns:{args.public_host}:{args.turn_tls_port}?transport=tcp"]}
    # A client config with expires:0 is invalid; persistent configs omit it.
    web_config = {"signaling_url": endpoint}
    if expires:
        web_config["expires"] = expires
    external = args.public_ip if bind == args.public_ip else args.public_ip + "/" + bind
    turn_lines = [f"listening-ip={bind}", f"relay-ip={bind}", f"external-ip={external}",
                  f"listening-port={args.turn_port}", f"tls-listening-port={args.turn_tls_port}",
                  f"min-port={args.relay_min}", f"max-port={args.relay_max}",
                  f"realm={args.public_host}", "fingerprint", "use-auth-secret", f"static-auth-secret={secret}",
                  f"cert={args.certificate}", f"pkey={args.private_key}",
                  "no-cli", "no-tcp-relay", "no-dtls", "no-multicast-peers", "no-software-attribute",
                  f"total-quota={args.max_clients * 2}", "user-quota=16", f"max-bps={args.turn_allocation_bytes_per_second}",
                  f"bps-capacity={args.turn_bytes_per_second}", "stale-nonce=600", "relay-threads=2",
                  "log-file=stdout", "simple-log", "pidfile=/run/wuwa-turn/turn.pid", "userdb=/run/wuwa-turn/turndb"]
    # Keep private management networks unreachable. Do not deny the public relay
    # IP: two players using this same TURN instance must reach each other's relay.
    for denied in ("0.0.0.0-0.255.255.255", "10.0.0.0-10.255.255.255",
                   "100.64.0.0-100.127.255.255", "127.0.0.0-127.255.255.255",
                   "169.254.0.0-169.254.255.255", "172.16.0.0-172.31.255.255",
                   "192.168.0.0-192.168.255.255", "198.18.0.0-198.19.255.255",
                   "224.0.0.0-255.255.255.255", "::", "::1", "::ffff:0:0-::ffff:ffff:ffff",
                   "fc00::-fdff:ffff:ffff:ffff:ffff:ffff:ffff:ffff",
                   "fe80::-febf:ffff:ffff:ffff:ffff:ffff:ffff:ffff"):
        turn_lines.append("denied-peer-ip=" + denied)
    # Some coturn builds match an IPv4 relay address against the IPv6 :: deny rule.
    # Permit only this relay's public address, never the local address behind NAT.
    if ipaddress.IPv4Address(args.public_ip).is_global:
        turn_lines.append("allowed-peer-ip=" + args.public_ip)
    encode = lambda data: json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    files = {"gateway.json": encode(gateway), "turn-credentials.json": encode(turn),
             "web-config.json": encode(web_config), "server-address.txt": endpoint + "\n",
             "turnserver.conf": "\n".join(turn_lines) + "\n",
             "signaling.env": f"SIGNAL_PORT={args.signal_port}\nSIGNAL_BIND=127.0.0.1\n"}
    # Never replace an existing directory, including a symlink or partial setup.
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, contents in files.items():
        fd = os.open(args.output / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(contents)
    return len(files)


def main():
    cli = parser()
    args = cli.parse_args()
    try:
        count = generate(args)
    except FileExistsError:
        cli.exit(1, "Output already exists; existing addresses and secrets were left untouched. Use a NEW private directory.\n")
    except ValueError as error:
        cli.exit(1, str(error) + "\n")
    except OSError:
        cli.exit(1, "Could not write private configuration. Inspect permissions and any partial output before retrying.\n")
    print(f"SERVER_CONFIG_READY: {count} private files generated; no services started")
    print("Share ONLY server-address.txt with players. Keep the other files on the server.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
