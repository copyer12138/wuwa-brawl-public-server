"""Loopback regional admission service behind the existing authenticated WSS gateway."""
import argparse
import asyncio
import json
import logging
import math
import re
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout, WSMsgType, web


def envelope(kind, request, payload):
    return {"protocol": 2, "type": kind, "request_id": request, "payload": payload}


def numeric_prefix(node_id):
    """Match the authority's bijective base-36 encoding, including leading zeroes."""
    number = 0
    for char in node_id:
        number = number * 36 + "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789".index(char) + 1
    return str(number)


def load_nodes(path):
    if path.stat().st_size > 65536:
        raise ValueError("Regional registry too large")
    entries = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(entries, list) or not 1 <= len(entries) <= 16:
        raise ValueError("Expected 1..16 registered nodes")
    nodes = {}
    for cfg in entries:
        node_id = cfg["id"]
        url = urlsplit(cfg["player_url"])
        if (not re.fullmatch(r"[A-Z0-9]{1,4}", node_id) or node_id in nodes
                or not re.fullmatch(r"[a-fA-F0-9]{64}", cfg["key"])
                or type(cfg["control_port"]) is not int or not 1 <= cfg["control_port"] <= 65535
                or type(cfg.get("drain", False)) is not bool or url.scheme != "wss"
                or not url.hostname or url.username is not None or url.password is not None or url.fragment
                or any(c.isspace() for c in cfg["player_url"])):
            raise ValueError("Invalid regional node configuration")
        if any(n["control_port"] == cfg["control_port"] or n["player_url"] == cfg["player_url"] for n in nodes.values()):
            raise ValueError("Each node needs its own control port and player entrance")
        nodes[node_id] = cfg
    return nodes


class Directory:
    LIST_CACHE_SECONDS = 1.0

    def __init__(self, nodes):
        self.nodes = nodes
        self.poll = None
        self.list_cache_until = 0.0
        self.allocating = {name: 0 for name in nodes}
        self.session = None

    async def call(self, node, op, **body):
        # Remote machines are reached by private tunnels terminating on loopback.
        # No address or credential is taken from a player request.
        try:
            async with asyncio.timeout(1.5):
                async with self.session.ws_connect(f"http://127.0.0.1:{node['control_port']}",
                                                   max_msg_size=65536) as ws:
                    await ws.send_json(envelope("region_control", 1, dict(body, op=op, key=node["key"])))
                    m = await ws.receive_json()
                    if m["protocol"] == 2 and m["request_id"] == 1 and isinstance(m["payload"], dict):
                        return m["type"], m["payload"]
        except (OSError, ClientError, TimeoutError, TypeError, KeyError, ValueError):
            pass
        return "error", {"reason": "service_unavailable"}

    async def snapshot(self):
        async def read(name, node):
            kind, s = await self.call(node, "status", include_active=True, include_private=True)
            if (kind == "region_status" and s.get("id") == name and isinstance(s.get("content_version"), str)
                    and type(s.get("pressure")) in (int, float) and math.isfinite(s["pressure"]) and s["pressure"] >= 0
                    and type(s.get("limit")) in (int, float) and 1 <= s["limit"] <= 32
                    and isinstance(s.get("rooms"), list) and len(s["rooms"]) <= 32):
                return name, s
            return name, None
        states = dict(await asyncio.gather(*(read(k, v) for k, v in self.nodes.items())))
        self.list_cache_until = asyncio.get_running_loop().time() + self.LIST_CACHE_SECONDS
        return states

    async def handle(self, kind, body):
        version = body.get("content_version")
        if not isinstance(version, str) or not 1 <= len(version) <= 128:
            return "error", {"reason": "protocol_mismatch"}
        if kind != "list_rooms" and body.get("region_routing") != 1:
            return "error", {"reason": "protocol_mismatch"}
        fresh_list = kind == "list_rooms" and asyncio.get_running_loop().time() < self.list_cache_until
        if self.poll is None or (self.poll.done() and not fresh_list):
            self.list_cache_until = 0.0
            self.poll = asyncio.create_task(self.snapshot())
        states = await asyncio.shield(self.poll)
        compatible = {n: s for n, s in states.items() if s and s["content_version"] == version}
        if not compatible:
            return "error", {"reason": "protocol_mismatch" if any(states.values()) else "service_unavailable"}
        rooms = {r["room_id"]: (n, r) for n, s in compatible.items() for r in s["rooms"]
                 if r.get("visibility") in ("public", "private") and r.get("content_version") == version}
        available = [n for n, s in compatible.items() if not self.nodes[n].get("drain") and s["pressure"] < 1]
        if kind == "list_rooms":
            show_active = body.get("include_active") is True
            show_private = body.get("include_private") is True
            rows = [r for _, r in rooms.values() if (show_private or r["visibility"] == "public")
                    and (show_active or r.get("phase", "selection") == "selection")]
            rows.sort(key=lambda r: (r.get("phase", "selection") != "selection", r["visibility"] == "private",
                                     r["players"] >= r["capacity"]))
            return "rooms", {"rooms": rows[:100], "can_create_room": bool(available)}
        if kind == "join_room":
            if "room_id" not in body and isinstance(body.get("code"), str):
                code = body["code"]
                name = None
                if re.fullmatch(r"[1-9][0-9]{6,12}", code):
                    name = next((node for node in self.nodes if numeric_prefix(node) == code[:-6]), None)
                elif re.fullmatch(r"[A-Z0-9]{1,4}-[0-9A-F]{8}", code):
                    name = code.split("-", 1)[0]
            elif isinstance(body.get("room_id"), str) and "code" not in body:
                target = rooms.get(body["room_id"])
                name = target[0] if target and target[1]["visibility"] == "public" else None
            else:
                name = None
            if name not in self.nodes:
                return "error", {"reason": "room_not_found"}
            if name not in compatible:
                return "error", {"reason": "protocol_mismatch" if states[name] else "service_unavailable"}
            return "room_route", {"signaling_url": self.nodes[name]["player_url"], "content_version": version}
        spec = {key: body.get(key) for key in ("name", "capacity", "visibility")}
        if (not isinstance(spec["name"], str) or not 1 <= len(spec["name"]) <= 16 or spec["capacity"] not in (4, 5)
                or spec["visibility"] not in ("public", "private")):
            return "error", {"reason": "invalid_room_configuration"}
        available.sort(key=lambda n: compatible[n]["pressure"] + self.allocating[n] / compatible[n]["limit"])
        failure = "region_full"
        for name in available:
            self.allocating[name] += 1
            try:
                result, reply = await self.call(self.nodes[name], "reserve", id=name, content_version=version, room=spec)
            finally:
                self.allocating[name] -= 1
                self.list_cache_until = 0.0
            if result == "region_reserved" and re.fullmatch(r"[0-9a-f]{32}", str(reply.get("ticket", ""))):
                return "room_route", {"signaling_url": self.nodes[name]["player_url"],
                                      "content_version": version, "ticket": reply["ticket"]}
            if reply.get("reason") == "invalid_room_configuration":
                return "error", {"reason": "invalid_room_configuration"}
            if reply.get("reason") != "service_full":
                failure = "service_unavailable"
        return "error", {"reason": failure}

    def app(self, registry=None):
        active = self
        stamp = None

        def current():
            nonlocal active, stamp
            if registry is None:
                return active
            try:
                revision = registry.stat().st_mtime_ns
                if revision != stamp:
                    stamp = revision
                    updated = Directory(load_nodes(registry))
                    updated.session = self.session
                    active = updated
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                logging.warning("Regional node registry unavailable or invalid; keeping last valid configuration")
            return active

        async def session(_app):
            async with ClientSession(timeout=ClientTimeout(total=2)) as self.session:
                yield
                if self.poll and not self.poll.done():
                    self.poll.cancel()
                    await asyncio.gather(self.poll, return_exceptions=True)

        async def socket(request):
            ws = web.WebSocketResponse(max_msg_size=65536, compress=False)
            await ws.prepare(request)
            last = 0
            async for frame in ws:
                try:
                    if frame.type != WSMsgType.TEXT: break
                    m = frame.json()
                    seq = m["request_id"]
                    if (m["protocol"] != 2 or type(seq) is not int or not last < seq <= 2147483647
                            or m["type"] not in ("list_rooms", "create_room", "join_room") or not isinstance(m["payload"], dict)):
                        break
                    last = seq
                    async with asyncio.timeout(5):
                        kind, payload = await current().handle(m["type"], m["payload"])
                    await ws.send_json(envelope(kind, seq, payload))
                except TimeoutError:
                    await ws.send_json(envelope("error", last, {"reason": "service_unavailable"}))
                except (ValueError, TypeError, KeyError):
                    break
            return ws

        app = web.Application()
        app.cleanup_ctx.append(session)
        app.router.add_get("/", socket)
        return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("nodes", type=Path)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    web.run_app(Directory(load_nodes(args.nodes)).app(args.nodes), host="127.0.0.1", port=args.port, access_log=None)
