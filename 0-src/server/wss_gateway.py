"""Bounded TLS entrance for self-hosted signaling services.

Only the fixed loopback signaling destination is forwarded, never arbitrary URLs.
This does not carry game traffic; WebRTC remains responsible for game data.
"""
import asyncio
import hashlib
import os
from datetime import datetime, timezone
from logging.handlers import TimedRotatingFileHandler
import argparse
import hmac
import ipaddress
import json
import logging
import math
import re
import ssl
import sys
import time
from pathlib import Path
from collections import Counter

from aiohttp import ClientError, ClientSession, ClientTimeout, WSMsgType, web


def open_log(path):
    if not path:
        return None
    handler = TimedRotatingFileHandler(path, when="midnight", utc=True, backupCount=13, encoding="utf-8")
    # Sample data is deliberately kept out of the gateway and HTTP access logs.
    logger = logging.Logger("wuwa-route", level=logging.INFO)
    logger.addHandler(handler)
    return logger


class RoomRoutes:
    def __init__(self, logger):
        self.logger = logger
        self.clear()

    def clear(self):
        self.session = self.tag = None
        self.local = 0
        self.peers = set()
        self.tokens = 20
        self.last = time.monotonic()

    def upstream(self, envelope):
        """Only trusted signaling responses establish a reporter's identity."""
        if not self.logger:
            return False
        body = envelope.get("payload", {})
        session = body.get("session_id")
        kind = envelope["type"]
        if kind == "room_joined":
            self.clear()
            self.session = session
            self.tag = hashlib.sha256(session.encode()).hexdigest()[:16]
            self.local = int(body["local_peer_id"])
            self.peers = set(body["peers"])
            body["route_log_v"] = 1
            return True
        if session and session == self.session:
            if kind == "peer_joined":
                self.peers.add(body["peer_id"])
            elif kind == "peer_left":
                if body["peer_id"] == self.local:
                    self.clear()
                else:
                    self.peers.discard(body["peer_id"])
            elif kind == "room_closed":
                self.clear()
        return False

    def sample(self, body):
        if not self.logger or not self.session or body.get("session_id") != self.session:
            return
        fields = {"peer", "state", "route", "rtt_ms", "tx", "rx", "connect_ms", "session_id"}
        if set(body) != fields:
            return
        def integer(value, maximum):
            return type(value) in (int, float) and 0 <= value <= maximum and value == int(value)
        peer = body["peer"]
        if (not integer(peer, 2147483647) or peer == self.local or peer not in self.peers
                or (self.local != 1 and peer != 1)):
            return
        if (body["state"] not in ("new", "connecting", "connected", "disconnected", "failed", "closed", "unknown")
                or body["route"] not in ("unknown", "direct", "relay")):
            return
        for key, maximum in (("rtt_ms", 3600000), ("connect_ms", 86400000), ("tx", 2**53-1), ("rx", 2**53-1)):
            if body[key] is not None and not integer(body[key], maximum):
                return
        now = time.monotonic()
        self.tokens = min(20, self.tokens + (now - self.last) * 2)
        self.last = now
        if self.tokens < 1:
            return
        self.tokens -= 1
        record = {key: body[key] for key in fields - {"session_id"}}
        record.update(room=self.tag, local=self.local, at=datetime.now(timezone.utc).isoformat(timespec="milliseconds"))
        self.logger.info(json.dumps(record, separators=(",", ":")))


class Bucket:
    """Monotonic token bucket; denied attempts never reset the refill time."""
    def __init__(self, capacity, rate, now):
        self.capacity, self.rate, self.tokens, self.updated = capacity, rate, capacity, now

    def take(self, now, amount=1):
        self.tokens = min(self.capacity, self.tokens + max(0, now - self.updated) * self.rate)
        self.updated = now
        if amount > self.tokens:
            return False
        self.tokens -= amount
        return True


class Admission:
    """Bounded source budgets survive reconnects. Never trust forwarded headers."""
    MAX_IPS = 4096
    IDLE_TTL = 300
    ACTIONS = {"list_rooms": (6, .5), "create_room": (4, 1 / 15), "join_room": (12, .2)}

    def __init__(self, config, clock=time.monotonic):
        self.clock = clock
        self.max_clients = config.get("max_clients", 16)
        self.max_per_ip = config.get("max_clients_per_ip", 8)
        for value in (self.max_clients, self.max_per_ip):
            if type(value) is not int or not 1 <= value <= 64:
                raise ValueError("Connection limits must be integers in 1..64")
        self.sources = {}
        self.rejected = Counter()
        self.connections = 0
        self.attempts = Bucket(40, 10, clock())
        self.next_sweep = clock() + 30

    @staticmethod
    def source_key(transport):
        peer = transport.get_extra_info("peername") if transport else None
        if not peer:
            return None
        try:
            address = ipaddress.ip_address(peer[0])
            if isinstance(address, ipaddress.IPv6Address):
                address = address.ipv4_mapped or ipaddress.ip_network(f"{address}/64", strict=False).network_address
            return str(address)
        except ValueError:
            return None

    def attempt(self, key):
        now = self.clock()
        if not key:
            self.rejected["connection_rate"] += 1
            return None
        if now >= self.next_sweep:
            self.sources = {k: v for k, v in self.sources.items()
                            if v["active"] or now - v["seen"] < self.IDLE_TTL}
            self.next_sweep = now + 30
        source = self.sources.get(key)
        if source is None:
            # Do not evict a recent source: eviction would reset its budgets.
            if len(self.sources) >= self.MAX_IPS:
                self.rejected["source_table_full"] += 1
                return None
            # Only new sources need a global check before allocating a record.
            if not self.attempts.take(now):
                self.rejected["connection_rate"] += 1
                return None
            source = {"active": 0, "seen": now, "connect": Bucket(12, .5, now),
                      "messages": Bucket(256, 128, now), "bytes": Bucket(524288, 131072, now),
                      "actions": {k: Bucket(*v, now) for k, v in self.ACTIONS.items()}}
            self.sources[key] = source
            source["connect"].take(now)
            return source
        source["seen"] = now
        if not source["connect"].take(now):
            self.rejected["connection_rate"] += 1
            return None
        # Repeated attempts already denied for one IP must not consume the
        # shared budget and lock out every other address.
        if not self.attempts.take(now):
            self.rejected["connection_rate"] += 1
            return None
        return source

    def reserve(self, source):
        if self.connections >= self.max_clients or source["active"] >= self.max_per_ip:
            self.rejected["connection_capacity"] += 1
            return False
        self.connections += 1
        source["active"] += 1
        return True

    def release(self, source):
        self.connections -= 1
        source["active"] -= 1
        source["seen"] = self.clock()


def parse_envelope(text):
    # Bound nesting before JSON decoding, including malicious arrays/unknown keys.
    depth, quoted, escaped = 0, False, False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > 8:
                raise ValueError("JSON nesting limit")
        elif char in "]}":
            depth -= 1

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON field")
            result[key] = value
        return result

    def constant(_value):
        raise ValueError("Non-finite JSON number")

    def finite_float(raw):
        value = float(raw)
        if not math.isfinite(value):
            raise ValueError("Non-finite JSON number")
        return value

    value = json.loads(text, object_pairs_hook=unique, parse_constant=constant, parse_float=finite_float)
    if not isinstance(value, dict) or set(value) != {"protocol", "type", "request_id", "payload"}:
        raise ValueError("Invalid envelope")
    request = value["request_id"]
    if (type(value["protocol"]) not in (int, float) or value["protocol"] != 2
            or type(request) not in (int, float) or not math.isfinite(request)
            or not 0 <= request <= 2147483647 or int(request) != request
            or not isinstance(value["payload"], dict) or len(value["payload"]) > 8
            or not isinstance(value["type"], str)
            or value["type"] not in ("list_rooms", "create_room", "join_room", "relay", "leave_room",
                                      "room_status", "reject_peer", "latency_echo", "route_sample", "battle_signal")
            or (value["type"] in Admission.ACTIONS) != (request > 0)):
        raise ValueError("Invalid envelope fields")
    return value


def network_group(source, salt):
    address = ipaddress.ip_address(source)
    prefix = ipaddress.ip_network((address, 24 if address.version == 4 else 64), strict=False)
    return hmac.digest(salt, prefix.network_address.packed, "sha256")[:16].hex()


def validate_config(config):
    """Reject typos and ambiguous values before opening any listening socket."""
    fields = {"token", "expires", "bind", "port", "signal_port", "certificate", "private_key",
              "max_clients", "max_clients_per_ip", "account_sessions"}
    if not isinstance(config, dict) or set(config) - fields:
        raise ValueError("Gateway configuration must be an object with documented fields only")
    if not isinstance(config.get("token"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", config["token"]):
        raise ValueError("token must contain 32..128 URL-safe characters")
    expires = config.get("expires")
    if type(expires) is not int or not 0 <= expires <= 253402300799 or (expires and expires <= time.time()):
        raise ValueError("expires must be 0 (persistent) or a future Unix timestamp")
    for key, default in (("port", 443), ("signal_port", 28808)):
        value = config.get(key, default)
        if type(value) is not int or not 1 <= value <= 65535:
            raise ValueError(f"{key} must be an integer in 1..65535")
    if config.get("port", 443) == config.get("signal_port", 28808):
        raise ValueError("WSS and signaling ports must differ")
    if not isinstance(config.get("bind", "127.0.0.1"), str):
        raise ValueError("bind must be a local listening IP address")
    try:
        ipaddress.ip_address(config.get("bind", "127.0.0.1"))
    except (ValueError, TypeError):
        raise ValueError("bind must be a local listening IP address") from None
    Admission(config)
    if type(config.get("account_sessions", False)) is not bool:
        raise ValueError("account_sessions must be boolean")


def make_app(config, community=None):
    validate_config(config)
    token, expires = config["token"], config["expires"]
    upstream = "http://127.0.0.1:%d" % config.get("signal_port", 28808)
    route_logger = open_log(os.environ.get("WUWA_ROUTE_LOG"))
    active = set()
    admission = Admission(config)
    quality_salt = os.urandom(32) if not community and os.getenv("WUWA_NETWORK_QUALITY") == "1" else None
    # One configured gateway owns all official regions' Toy window sessions.
    accounts = {}
    population = {}
    account_sockets = set()
    account_admission = Admission(config)

    async def clients(app):
        async with ClientSession(timeout=ClientTimeout(total=None, sock_connect=5)) as session:
            app["upstream_session"] = session
            yield

    async def shutdown(_app):
        for socket in tuple(active | account_sockets):
            await socket.close(code=1001)

    async def rejection_log(_app):
        async def report():
            while True:
                await asyncio.sleep(60)
                if admission.rejected:
                    # Fixed category names only: no URLs, tokens, IPs or payloads.
                    logging.warning("wuwa_guard rejected=%s active=%d sources=%d",
                                    dict(admission.rejected), admission.connections, len(admission.sources))
                    admission.rejected.clear()
        task = asyncio.create_task(report())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def relay(source, destination, probe, routes, budget=None, group=None):
        from_client = budget is not None
        messages = Bucket(192, 64, admission.clock())
        byte_budget = Bucket(524288, 131072, admission.clock())
        async for message in source:
            if community and not from_client and message.type == WSMsgType.TEXT:
                now = admission.clock()
                if not messages.take(now) or not byte_budget.take(now, len(message.data.encode("utf-8"))):
                    await source.close(code=1008, message=b"rate_limited")
                    return
                try:
                    reply = json.loads(message.data)
                    if (not isinstance(reply, dict) or set(reply) != {"protocol", "type", "request_id", "payload"}
                            or reply["protocol"] != 2 or not isinstance(reply["payload"], dict)
                            or reply["type"] not in ("rooms", "room_joined", "peer_joined", "peer_left", "room_closed",
                                                     "relay", "battle_signal", "latency_probe", "error")):
                        raise ValueError
                except (ValueError, RecursionError):
                    await source.close(code=1008, message=b"invalid_message")
                    return
            if from_client and message.type in (WSMsgType.TEXT, WSMsgType.BINARY, WSMsgType.PING, WSMsgType.PONG):
                now = admission.clock()
                budget["seen"] = now
                size = len(message.data.encode("utf-8")) if message.type == WSMsgType.TEXT else len(message.data)
                if not (messages.take(now) and budget["messages"].take(now)
                        and byte_budget.take(now, size) and budget["bytes"].take(now, size)):
                    admission.rejected["message_rate"] += 1
                    await source.close(code=1008, message=b"rate_limited")
                    return
            if message.type == WSMsgType.TEXT:
                if from_client:
                    try:
                        value = parse_envelope(message.data)
                    except (ValueError, RecursionError, OverflowError):
                        admission.rejected["invalid_message"] += 1
                        await source.close(code=1008, message=b"invalid_message")
                        return
                    if value["type"] == "route_sample":
                        routes.sample(value["payload"])
                        continue
                    if value["type"] == "leave_room" and value["payload"].get("session_id") == routes.session:
                        routes.clear()
                    action = budget["actions"].get(value["type"])
                    if action is not None and not action.take(admission.clock()):
                        admission.rejected["action_" + value["type"]] += 1
                        await asyncio.wait_for(source.send_str(json.dumps({"protocol": 2, "type": "error",
                            "request_id": value["request_id"], "payload": {"reason": "rate_limited"}})), 5)
                        continue
                    if value["type"] == "list_rooms" and value["payload"].get("measure_gateway") is True:
                        await asyncio.wait_for(source.send_json({"protocol": 2, "type": "gateway_ack",
                            "request_id": value["request_id"], "payload": {}}), 5)
                    if value["type"] in ("create_room", "join_room"):
                        value["payload"].pop("_network_group", None)
                        if group is not None:
                            value["payload"]["_network_group"] = group
                        await asyncio.wait_for(destination.send_json(value), 5)
                        continue
                else:
                    try:
                        value = json.loads(message.data)
                        payload = value.get("payload") if isinstance(value, dict) else None
                        if isinstance(payload, dict) and routes.upstream(value):
                            await asyncio.wait_for(destination.send_str(json.dumps(value)), 5)
                            continue
                        nonce = payload.get("nonce") if isinstance(payload, dict) else None
                        is_probe = (value.get("protocol") == 2 and value.get("type") == "latency_probe"
                                    and value.get("request_id") == 0 and isinstance(nonce, str)
                                    and len(nonce) == 16 and all(c in "0123456789abcdef" for c in nonce))
                    except (ValueError, AttributeError):
                        is_probe = False
                    if is_probe:
                        # Browser networking answers PING independently of the
                        # game's animation frames, even while its tab is hidden.
                        probe["nonce"] = nonce.encode("ascii")
                        await destination.ping(probe["nonce"])
                        continue
                await asyncio.wait_for(destination.send_str(message.data), 5)
            elif from_client and message.type == WSMsgType.PONG:
                nonce = probe.get("nonce")
                if nonce is not None and message.data == nonce:
                    probe.clear()  # Never accept duplicate or unrelated PONGs.
                    await asyncio.wait_for(destination.send_str(json.dumps({"protocol": 2, "type": "latency_echo",
                        "request_id": 0, "payload": {"nonce": nonce.decode("ascii")}})), 5)
            elif from_client and message.type == WSMsgType.PING:
                await source.pong(message.data)
            elif message.type == WSMsgType.BINARY:
                # Protocol v2 is JSON text only.
                admission.rejected["binary_message"] += 1
                await source.close(code=1003)
                return
            else:
                return

    @web.middleware
    async def entrance(request, handler):
        guard = account_admission if request.match_info.route.name == "account_session" else admission
        budget = guard.attempt(Admission.source_key(request.transport))
        if budget is None:
            raise web.HTTPTooManyRequests(headers={"Retry-After": "5"})
        request["source_budget"] = budget
        return await handler(request)

    async def account_handler(request):
        if (expires and time.time() >= expires) or not hmac.compare_digest(
                request.match_info["token"].encode(), token.encode()):
            raise web.HTTPNotFound()
        ws = web.WebSocketResponse(max_msg_size=4096, heartbeat=20, compress=False)
        if not ws.can_prepare(request).ok:
            raise web.HTTPBadRequest()
        budget = request["source_budget"]
        if len(account_sockets) >= 4096 or budget["active"] >= 16:
            raise web.HTTPTooManyRequests()
        budget["active"] += 1
        account_sockets.add(ws)
        account = None
        region = ""
        def select_region(new_region):
            nonlocal region
            if region == new_region:
                return
            if region:
                population[region] -= 1
                if not population[region]:
                    del population[region]
            region = new_region
            if region:
                population[region] = population.get(region, 0) + 1

        try:
            await ws.prepare(request)
            msg = await ws.receive(timeout=5)
            if msg.type != WSMsgType.TEXT or not re.fullmatch(r"[a-f0-9]{64}", msg.data):
                await ws.close(code=1008)
                return ws
            account = msg.data
            if account in accounts:
                await ws.send_str("occupied")
                return ws
            accounts[account] = ws
            await ws.send_str("allowed")
            # Older clients ignore frames after 'allowed'. New clients wait for this
            # capability before sending anything to a gateway running the old protocol.
            await ws.send_str("presence_ready")
            messages = Bucket(24, 4, time.monotonic())
            while not expires or time.time() < expires:
                msg = await ws.receive(timeout=max(.1, expires - time.time()) if expires else None)
                if msg.type != WSMsgType.TEXT:
                    break
                if not messages.take(time.monotonic()):
                    await ws.close(code=1008)
                    break
                try:
                    data = json.loads(msg.data)
                except (ValueError, RecursionError):
                    break
                if not isinstance(data, dict):
                    break
                if data.get("type") == "select":
                    key = data.get("region")
                    if not isinstance(key, str) or (key and not re.fullmatch(r"[0-9a-f]{64}", key)):
                        break
                    select_region(key)
                elif data.get("type") == "counts":
                    keys, seq = data.get("regions"), data.get("id")
                    if (type(seq) is not int or not 0 < seq <= 2147483647 or not isinstance(keys, list)
                            or len(keys) > 40 or any(not isinstance(k, str) or not re.fullmatch(r"[0-9a-f]{64}", k) for k in keys)):
                        break
                    await ws.send_json({"id": seq, "counts": {k: population.get(k, 0) for k in keys}})
                else:
                    break
        except (asyncio.TimeoutError, ConnectionError):
            pass
        finally:
            select_region("")
            if accounts.get(account) is ws:
                del accounts[account]
            account_sockets.discard(ws)
            budget["active"] -= 1
            budget["seen"] = account_admission.clock()
            if ws.prepared:
                await ws.close()
        return ws

    async def socket_handler(request):
        supplied = request.match_info["token"]
        valid = community.online(supplied) if community else hmac.compare_digest(supplied.encode(), token.encode())
        if (expires and time.time() >= expires) or not valid:
            admission.rejected["access_denied"] += 1
            raise web.HTTPNotFound()
        downstream = web.WebSocketResponse(max_msg_size=65536, heartbeat=20, autoping=False, compress=False)
        if not downstream.can_prepare(request).ok:
            raise web.HTTPBadRequest()
        budget = request["source_budget"]
        if not admission.reserve(budget):
            raise web.HTTPTooManyRequests(headers={"Retry-After": "5"})
        # Reserve capacity before awaiting the upstream handshake.
        active.add(downstream)
        try:
            backend_connection = (community.connect(supplied) if community else
                                  request.app["upstream_session"].ws_connect(upstream, max_msg_size=65536, heartbeat=20))
            async with backend_connection as backend:
                await downstream.prepare(request)
                probe = {}
                routes = RoomRoutes(route_logger)
                group = network_group(Admission.source_key(request.transport), quality_salt) if quality_salt else None
                tasks = [asyncio.create_task(relay(downstream, backend, probe, routes, budget, group)),
                         asyncio.create_task(relay(backend, downstream, probe, routes))]
                try:
                    timeout = max(0, expires - time.time()) if expires else None
                    await asyncio.wait(tasks, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        except (ClientError, OSError, asyncio.TimeoutError):
            if not downstream.prepared:
                raise web.HTTPServiceUnavailable() from None
        finally:
            active.discard(downstream)
            admission.release(budget)
            if downstream.prepared:
                await downstream.close()
        return downstream

    app = web.Application(client_max_size=65536, middlewares=[entrance])
    app.cleanup_ctx.append(clients)
    app.cleanup_ctx.append(rejection_log)
    app.on_shutdown.append(shutdown)
    app.router.add_get("/ws/{token}", socket_handler)
    if community:
        community.install(app)
    if config.get("account_sessions"):
        app.router.add_get("/ws/{token}/account", account_handler, name="account_session")
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--check-config", action="store_true", help="Validate configuration and load TLS files without listening")
    args = parser.parse_args()
    try:
        config = json.loads(args.config.read_text(encoding="utf-8"))
        validate_config(config)
        for field in ("certificate", "private_key"):
            if not isinstance(config.get(field), str) or not config[field]:
                raise ValueError(f"{field} must be a TLS file path")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(config["certificate"], config["private_key"])
    except (OSError, ValueError, TypeError):
        # Never include configuration values or TLS paths in service logs.
        print("GATEWAY_CONFIG_ERROR: check documented fields, expiry and readable matching TLS files", file=sys.stderr)
        return 1
    if args.check_config:
        print("GATEWAY_CONFIG_OK")
        return 0
    # Do not log request URLs, which contain the shared entrance token.
    web.run_app(make_app(config), host=config.get("bind", "127.0.0.1"), port=config.get("port", 443),
                ssl_context=context, access_log=None, print=None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
