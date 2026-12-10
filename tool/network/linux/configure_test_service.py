"""Configure an explicitly provisioned, isolated Linux test service.

Run as root after installing dependencies and the minimal signaling bundle.
Does not change firewalls, existing services, or automatically start anything.
Public addresses and generated credentials stay outside the repository.
"""
import argparse
import grp
import ipaddress
import json
import os
from pathlib import Path
import secrets
import time

parser = argparse.ArgumentParser()
parser.add_argument('--public-ip', required=True, type=ipaddress.IPv4Address)
parser.add_argument('--bind-ip', required=True, type=ipaddress.IPv4Address)
parser.add_argument('--entry-days', type=int, default=30, help='Validity of a newly generated Web entry')
parser.add_argument('--turn-bytes-per-second', type=int, default=1000000, help='Total TURN bandwidth budget per direction')
args = parser.parse_args()
if args.entry_days <= 0 or args.turn_bytes_per_second <= 0:
    parser.error('Validity and bandwidth must be positive')
base = Path('/opt/wuwa-online-test')
address = str(args.public_ip)
bind_address = str(args.bind_ip)
group = grp.getgrnam('wuwa-test').gr_gid

def write(path, text, mode=0o640):
    path = Path(path)
    path.write_text(text)
    path.chmod(mode)
    os.chown(path, 0, group)

private = base / 'deployment.json'
if private.exists():
    saved = json.loads(private.read_text())
else:
    saved = {'secret': secrets.token_hex(32), 'token': secrets.token_urlsafe(32), 'expires': int(time.time()) + args.entry_days * 86400}
    write(private, json.dumps(saved), 0o600)
turn_urls = [f'turn:{address}:3478?transport=udp', f'turn:{address}:3478?transport=tcp', f'turns:{address}:5349?transport=tcp']
write(base / 'turn-credentials.json', json.dumps({'secret': saved['secret'], 'urls': turn_urls}))
write(base / 'web-config.json', json.dumps({'signaling_url': f'wss://{address}/ws/{saved["token"]}', 'expires': saved['expires']}), 0o600)
write(base / 'turn-test.json', json.dumps({'expires': saved['expires'], 'iceServers': []}), 0o600)
tls = base / 'tls'
tls.mkdir(exist_ok=True)
tls.chmod(0o750)
os.chown(tls, 0, group)
write(base / 'gateway.json', json.dumps({'bind': bind_address, 'port': 443, 'signal_port': 28808,
    'token': saved['token'], 'expires': saved['expires'], 'certificate': str(tls / 'fullchain.pem'), 'private_key': str(tls / 'privkey.pem')}))
blocked = ['0.0.0.0-0.255.255.255','10.0.0.0-10.255.255.255','100.64.0.0-100.127.255.255',
    '127.0.0.0-127.255.255.255','169.254.0.0-169.254.255.255','172.16.0.0-172.31.255.255',
    '192.0.0.0-192.0.0.255','192.168.0.0-192.168.255.255','198.18.0.0-198.19.255.255',
    '224.0.0.0-255.255.255.255','::1','fc00::-fdff:ffff:ffff:ffff:ffff:ffff:ffff:ffff','fe80::-febf:ffff:ffff:ffff:ffff:ffff:ffff:ffff']
write(base / 'turnserver.conf', '\n'.join([
    f'listening-ip={bind_address}', f'relay-ip={bind_address}',
    *([f'external-ip={address}/{bind_address}'] if address != bind_address else []),
    'listening-port=3478', 'tls-listening-port=5349',
    'min-port=49160', 'max-port=49223', 'realm=wuwa-online-test', 'fingerprint', 'use-auth-secret',
    f'static-auth-secret={saved["secret"]}', 'no-cli', 'no-tcp-relay', 'no-dtls', 'no-multicast-peers',
    'no-software-attribute', 'total-quota=32', 'user-quota=16', 'max-bps=200000', f'bps-capacity={args.turn_bytes_per_second}',
    'stale-nonce=600', 'relay-threads=2', 'log-file=stdout', 'simple-log', 'pidfile=/run/wuwa-turn/turn.pid',
    f'cert={tls}/fullchain.pem', f'pkey={tls}/privkey.pem', *['denied-peer-ip=' + item for item in blocked], '']))

common = '''User=wuwa-test
Group=wuwa-test
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
Restart=on-failure
RestartSec=3
MemoryMax=192M
TasksMax=64
'''
write('/etc/systemd/system/wuwa-signaling.service', f'''[Unit]
Description=Wuwa game signaling test
After=network-online.target
Wants=network-online.target
[Service]
{common}StateDirectory=wuwa-signaling
Environment=HOME=/var/lib/wuwa-signaling
Environment=GODOT_BIN={base}/runtime/Godot_v4.7.2-stable_linux.x86_64
Environment=SIGNAL_BIND=127.0.0.1
Environment=SIGNAL_PORT=28808
Environment=WUWA_TURN_CONFIG={base}/turn-credentials.json
CPUQuota=100%
ExecStart=/bin/sh {base}/signaling/tool/network/linux/run_signaling.sh
[Install]
WantedBy=multi-user.target
''', 0o644)
write('/etc/systemd/system/wuwa-wss.service', f'''[Unit]
Description=Wuwa authenticated WSS test gateway
After=network-online.target wuwa-signaling.service
Wants=network-online.target wuwa-signaling.service
[Service]
{common}AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
ExecStart={base}/venv/bin/python {base}/signaling/0-src/server/wss_gateway.py {base}/gateway.json
[Install]
WantedBy=multi-user.target
''', 0o644)
write('/etc/systemd/system/wuwa-turn.service', f'''[Unit]
Description=Wuwa authenticated game TURN test
After=network-online.target
Wants=network-online.target
[Service]
{common}RuntimeDirectory=wuwa-turn
ExecStart=/usr/bin/turnserver -c {base}/turnserver.conf
[Install]
WantedBy=multi-user.target
''', 0o644)
write(base / 'deploy_cert.sh', f'''#!/bin/sh
set -eu
src={base}/acme/config/live/wuwa-ipv4
install -m 640 -o root -g wuwa-test "$src/fullchain.pem" {tls}/fullchain.pem
install -m 640 -o root -g wuwa-test "$src/privkey.pem" {tls}/privkey.pem
systemctl try-restart wuwa-wss.service wuwa-turn.service
''', 0o750)
write('/etc/systemd/system/wuwa-cert-renew.service', f'''[Unit]
Description=Renew Wuwa IP certificate
After=network-online.target
Wants=network-online.target
[Service]
Type=oneshot
RuntimeMaxSec=300
ExecStart={base}/venv/bin/certbot renew --quiet --no-random-sleep-on-renew --config-dir {base}/acme/config --work-dir {base}/acme/work --logs-dir {base}/acme/logs --deploy-hook {base}/deploy_cert.sh
''', 0o644)
write('/etc/systemd/system/wuwa-cert-renew.timer', '''[Unit]
Description=Check Wuwa short-lived certificate twice daily
[Timer]
OnCalendar=*-*-* 00,12:00:00
RandomizedDelaySec=3600
Persistent=true
[Install]
WantedBy=timers.target
''', 0o644)
print('Isolated game service configuration prepared; no secrets printed')
