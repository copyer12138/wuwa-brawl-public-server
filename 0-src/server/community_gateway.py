"""Public signaling rendezvous for home-hosted Windows matches. Separate from official regions."""
import argparse
import asyncio
import hashlib
import json
import re
import secrets
import ssl
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web, WSMsgType
from wss_gateway import make_app, Admission


@dataclass
class Host:
    control: web.WebSocketResponse
    source: str
    online: bool = False
    links: dict = field(default_factory=dict)


def bearer(request):
    value = request.headers.get("Authorization", "")
    return value[7:] if re.fullmatch(r"Bearer [0-9a-f]{64}", value) else ""


class Community:
    def __init__(self, origin, stun, max_hosts):
        url = urlsplit(origin)
        if (url.scheme != "wss" or not url.hostname or url.username or url.password
                or url.path or url.query or url.fragment):
            raise ValueError("Expected a public WSS origin")
        if not isinstance(stun, str) or (stun and not re.fullmatch(r'stun:[a-zA-Z0-9.\[\]:-]{1,240}', stun)):
            raise ValueError("Expected a STUN discovery address or an empty string")
        if type(max_hosts) is not int or not 1 <= max_hosts <= 16:
            raise ValueError("Expected 1..16 concurrent hosts")
        self.origin, self.stun = origin, stun
        self.max_hosts = max_hosts
        self.hosts = {}
        self.pending = {}

    def install(self, app):
        app.router.add_get("/community/host", self.control)
        app.router.add_get("/community/link", self.attach)
        app.on_shutdown.insert(0, self.shutdown)

    async def shutdown(self, _app):
        await asyncio.gather(*(h.control.close(code=1001) for h in tuple(self.hosts.values())))

    def online(self, token):
        host = self.hosts.get(token)
        return host is not None and host.online

    async def control(self, request):
        key = bearer(request)
        if not key:
            raise web.HTTPForbidden()
        token = hashlib.sha256(("wuwa-community/" + key).encode()).hexdigest()
        source = Admission.source_key(request.transport)
        if token in self.hosts or any(h.source == source for h in self.hosts.values()):
            raise web.HTTPConflict()
        if len(self.hosts) >= self.max_hosts:
            raise web.HTTPServiceUnavailable()
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=128, compress=False)
        host = self.hosts[token] = Host(ws, source)
        try:
            await ws.prepare(request)
            await ws.send_json({"stun": self.stun})
            msg = await ws.receive(timeout=30)
            if msg.type != WSMsgType.TEXT or msg.data != "ready":
                return ws
            host.online = True
            await ws.send_json({"address": self.origin + "/ws/" + token})
            await ws.receive()  # heartbeat handles half-open and sleeping hosts
        except (ConnectionError, asyncio.TimeoutError):
            pass
        finally:
            self.hosts.pop(token, None)
            for ticket, (connected, done) in tuple(host.links.items()):
                self.pending.pop(ticket, None)
                if not connected.done():
                    connected.set_exception(ConnectionError("Host disconnected"))
                done.set()
            await ws.close()
        return ws

    @asynccontextmanager
    async def connect(self, token):
        host = self.hosts.get(token)
        if not host or not host.online or len(host.links) >= 10:
            raise web.HTTPServiceUnavailable()
        ticket = secrets.token_hex(32)
        connected = asyncio.get_running_loop().create_future()
        done = asyncio.Event()
        self.pending[ticket] = host
        host.links[ticket] = connected, done
        try:
            await asyncio.wait_for(host.control.send_json({"connect": ticket}), 3)
            socket = await asyncio.wait_for(connected, 8)
            yield socket
        finally:
            self.pending.pop(ticket, None)
            host.links.pop(ticket, None)
            done.set()

    async def attach(self, request):
        ticket = bearer(request)
        host = self.pending.pop(ticket, None)
        if host is None:
            raise web.HTTPNotFound()
        connected, done = host.links[ticket]
        ws = web.WebSocketResponse(max_msg_size=65536, heartbeat=20, compress=False)
        await ws.prepare(request)
        try:
            if not connected.done():
                connected.set_result(ws)
                await done.wait()
        finally:
            await ws.close()
        return ws


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    cfg = json.loads(args.config.read_text(encoding="utf-8"))
    hub = Community(cfg["origin"], cfg["stun"], cfg["max_hosts"])
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cfg["certificate"], cfg["private_key"])
    app = make_app({"token": secrets.token_hex(32), "expires": 0, "max_clients": 64,
                    "max_clients_per_ip": 16}, hub)
    web.run_app(app, host=cfg["bind"], port=cfg["port"], ssl_context=tls, access_log=None)


if __name__ == "__main__":
    main()
