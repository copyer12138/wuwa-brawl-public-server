"""Real loopback HTTP/WebSocket gate checks; TLS/remote reachability are separate."""
import asyncio
import importlib.util
import json
import time
import sys
from unittest.mock import Mock, patch
from pathlib import Path
from aiohttp import ClientSession, WSServerHandshakeError, WSMsgType, web
from aiohttp.test_utils import TestServer

sys.dont_write_bytecode = True
path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[3] / "0-src/server/wss_gateway.py"
spec = importlib.util.spec_from_file_location("gateway", path)
gateway = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gateway)


def envelope(kind="relay", request=0, **payload):
    return json.dumps({"protocol": 2, "type": kind, "request_id": request, "payload": payload})


def route_checks():
    logger = Mock()
    routes = gateway.RoomRoutes(logger)
    sample = dict(session_id="session-a", peer=1, route="relay", state="connected", rtt_ms=35,
                  connect_ms=500, tx=10240, rx=4096)
    routes.sample(sample)
    logger.info.assert_not_called()
    joined = {"type": "room_joined", "payload": {"session_id": "session-a", "local_peer_id": 2, "peers": [1, 2, 3]}}
    assert routes.upstream(joined) and joined["payload"]["route_log_v"] == 1
    for invalid in ({"peer": 3}, {"peer": False}, {"session_id": "old"}, {"route": {}}, {"tx": -1}, {"ip": "test"}):
        routes.sample({**sample, **invalid})
    logger.info.assert_not_called()
    routes.sample(sample)
    row = json.loads(logger.info.call_args.args[0])
    assert row["local"] == 2 and row["peer"] == 1 and len(row["room"]) == 16
    assert "session_id" not in row and "session-a" not in row.values()
    routes.upstream({"type": "room_closed", "payload": {"session_id": "session-a"}})
    routes.sample(sample)
    logger.info.assert_called_once()


def policy_checks():
    route_checks()
    valid = {"token": "test-access-token-" * 3, "expires": 0}
    gateway.validate_config(valid)
    for fields in ({"expires": None}, {"expires": True}, {"expires": "0"}, {"expires": -1},
                   {"expires": int(time.time()) - 1}, {"expires": 10**100}, {"token": "x"},
                   {"token": "x" * 31 + "/"}, {"port": True}, {"signal_port": 0},
                   {"signal_port": 443}, {"bind": True}, {"bind": "example.com"},
                   {"max_clients": 65}, {"max_clients_per_ip": 0}, {"expire": 0}):
        try:
            gateway.validate_config({**valid, **fields})
        except ValueError:
            continue
        raise AssertionError("Invalid gateway configuration accepted")
    now = [0.0]
    policy = gateway.Admission({}, clock=lambda: now[0])
    first = policy.attempt("a")
    for _ in range(11):
        assert policy.attempt("a") is first
    assert policy.attempt("a") is None
    for _ in range(100):
        assert policy.attempt("a") is None
    assert policy.attempt("b") is not None, "Source budgets are independent"
    now[0] = 2
    assert policy.attempt("a") is first, "Budget refills without reconnect reset"
    for _ in range(12):
        assert first["actions"]["join_room"].take(now[0])
    assert not first["actions"]["join_room"].take(now[0])
    assert policy.reserve(first)
    policy.release(first)

    bounded = gateway.Admission({"max_clients": 2}, clock=lambda: 0.0)
    a, b, c = (bounded.attempt(key) for key in ("a", "b", "c"))
    assert bounded.reserve(a) and bounded.reserve(b)
    assert not bounded.reserve(c), "Global capacity protects against multiple IPs"
    bounded.release(a)
    assert bounded.reserve(c), "Released capacity is reusable"
    now[0] = 4
    assert policy.attempt("a") is first and not first["actions"]["join_room"].take(now[0])
    now[0] = 7
    assert first["actions"]["join_room"].take(now[0])
    policy.MAX_IPS = 2
    assert policy.attempt("c") is None, "Tracking table is bounded, no evict-to-reset"
    assert policy.reserve(first)
    now[0] = 400
    assert policy.attempt("c") is not None and policy.sources["a"] is first, "Keep active, expire idle entries"
    policy.release(first)

    class Transport:
        def __init__(self, ip): self.ip = ip
        def get_extra_info(self, name): return (self.ip, 1234)
    assert gateway.Admission.source_key(Transport("::ffff:192.0.2.1")) == "192.0.2.1"
    assert gateway.Admission.source_key(Transport("2001:db8::1")) == gateway.Admission.source_key(Transport("2001:db8::99"))
    for bad in ['[]', '{"protocol":2}', envelope(request=1), envelope("unknown"),
                envelope("join_room", True), envelope("join_room", 1.5), envelope("join_room", 2147483648),
                envelope("relay", x=float("nan")), envelope("relay", x=float("inf")),
                envelope("relay", x=1).replace('"x": 1', '"x": 1e9999'),
                envelope("relay")[:-1] + ',"protocol":2}',
                envelope("relay", x=[[[[[[[[[0]]]]]]]]])]:
        try:
            gateway.parse_envelope(bad)
            raise AssertionError("Malformed JSON/envelope accepted: " + bad[:100])
        except ValueError:
            pass
    assert gateway.parse_envelope(envelope("relay", sdp='brackets [[[[[[[[[[ and \\"'))["type"] == "relay"


async def run():
    policy_checks()
    received = []
    async def backend(request):
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for message in socket:
            received.append(message.data)
            if json.loads(message.data)["payload"].get("probe"):
                await socket.send_str(json.dumps({"protocol": 2, "type": "latency_probe", "request_id": 0,
                                                  "payload": {"nonce": "0123456789abcdef"}}))
            else:
                await socket.send_str(message.data)
        return socket
    app = web.Application()
    app.router.add_get("/", backend)
    async with TestServer(app) as origin:
        config = {"token": "test-access-token-" * 3, "expires": int(time.time()) + 30, "signal_port": origin.port}
        salt = bytes(range(32))
        assert gateway.network_group("192.0.2.1", salt) == gateway.network_group("192.0.2.99", salt)
        assert gateway.network_group("192.0.3.1", salt) != gateway.network_group("192.0.2.1", salt)
        assert gateway.network_group("2001:db8::1", salt) == gateway.network_group("2001:db8::2", salt)
        for enabled in ("0", "1"):
            with patch.dict(gateway.os.environ, WUWA_NETWORK_QUALITY=enabled):
                async with TestServer(gateway.make_app(config)) as gate, ClientSession() as client:
                    async with client.ws_connect(gate.make_url("/ws/" + config["token"])) as socket:
                        for seq, kind in enumerate(("create_room", "join_room"), start=1):
                            await socket.send_str(envelope(kind, seq, _network_group="spoofed"))
                            group = (await socket.receive_json(timeout=2))["payload"].get("_network_group")
                            assert (group is None) if enabled == "0" else (len(group) == 32 and group != "spoofed")
        # Permanent links must remain usable even as wall clock time advances.
        async with TestServer(gateway.make_app({**config, "expires": 0})) as gate, ClientSession() as client:
            with patch.object(gateway.time, "time", return_value=time.time() + 86400 * 365):
                async with client.ws_connect(gate.make_url("/ws/" + config["token"])) as socket:
                    await socket.send_str(envelope(persistent=True))
                    assert (await socket.receive(timeout=2)).data == envelope(persistent=True)
        # Temporary links retain the old deadline, including active sockets.
        expires = int(time.time()) + 10
        async with TestServer(gateway.make_app({**config, "expires": expires})) as gate, ClientSession() as client:
            with patch.object(gateway.time, "time", return_value=expires - .15):
                async with client.ws_connect(gate.make_url("/ws/" + config["token"])) as socket:
                    await socket.send_str(envelope(temporary=True))
                    assert (await socket.receive(timeout=2)).data == envelope(temporary=True)
                    assert (await socket.receive(timeout=2)).type in (WSMsgType.CLOSE, WSMsgType.CLOSED)
            with patch.object(gateway.time, "time", return_value=expires + 1):
                try:
                    await client.ws_connect(gate.make_url("/ws/" + config["token"]))
                    raise AssertionError("Expired entry admitted")
                except WSServerHandshakeError as error:
                    assert error.status == 404
        received.clear()
        async with TestServer(gateway.make_app(config)) as gate, ClientSession() as client:
            async with client.ws_connect(gate.make_url("/ws/" + config["token"])) as socket:
                for seq in range(1, 8):
                    query = envelope("list_rooms", seq, measure_gateway=True) if seq > 1 else envelope("list_rooms", seq)
                    await socket.send_str(query)
                    if seq == 7:
                        error = await socket.receive_json(timeout=2)
                        assert error["type"] == "error" and error["payload"]["reason"] == "rate_limited"
                    else:
                        if seq > 1:
                            assert await socket.receive_json(timeout=2) == json.loads(envelope("gateway_ack", seq))
                        assert (await socket.receive(timeout=2)).data == query
        received.clear()
        async with TestServer(gateway.make_app(config)) as gate, ClientSession() as client:
            try:
                await client.ws_connect(gate.make_url("/ws/wrong"))
                raise AssertionError("Invalid access token admitted")
            except WSServerHandshakeError as error:
                assert error.status == 404
            assert received == []
            async with client.ws_connect(gate.make_url("/ws/" + config["token"])) as socket:
                await socket.send_str(envelope())
                assert (await socket.receive(timeout=2)).data == envelope()
                await socket.send_bytes(b"not-json")
                assert (await socket.receive(timeout=2)).type in (WSMsgType.CLOSE, WSMsgType.CLOSED)
            assert received == [envelope()]
            async with client.ws_connect(gate.make_url("/ws/" + config["token"])) as socket:
                await socket.send_str("x" * 65537)
                assert (await socket.receive(timeout=2)).type in (WSMsgType.CLOSE, WSMsgType.CLOSED)
            assert len(received) == 1
            async with client.ws_connect(gate.make_url("/ws/" + config["token"]), autoping=False) as socket:
                await socket.send_str(envelope(probe=True))
                probe = await socket.receive(timeout=2)
                assert probe.type == WSMsgType.PING and probe.data == b"0123456789abcdef"
                assert received[-1] == envelope(probe=True), "Probe never waits for an application JSON echo"
                await socket.pong(b"wrong")
                await socket.ping(b"client-keepalive")
                keepalive = await socket.receive(timeout=2)
                assert keepalive.type == WSMsgType.PONG and keepalive.data == b"client-keepalive"
                assert received[-1] == envelope(probe=True), "Wrong PONG and keepalive cannot satisfy a latency probe"
                await socket.pong(probe.data)
                echo = json.loads((await socket.receive(timeout=2)).data)
                assert echo == {"protocol": 2, "type": "latency_echo", "request_id": 0,
                                "payload": {"nonce": "0123456789abcdef"}}
                count = len(received)
                await socket.pong(probe.data)
                await socket.send_str(envelope(after_duplicate=True))
                assert (await socket.receive(timeout=2)).data == envelope(after_duplicate=True)
                assert len(received) == count + 1, "Duplicate PONG cannot fabricate another echo"
            async with client.ws_connect(gate.make_url("/ws/" + config["token"]), autoping=False) as socket:
                count = len(received)
                await socket.pong(b"0123456789abcdef")
                await socket.send_str(envelope(new_connection=True))
                assert (await socket.receive(timeout=2)).data == envelope(new_connection=True)
                assert len(received) == count + 1, "New connection cannot reuse another connection's pending probe"
        async with TestServer(gateway.make_app(config)) as gate, ClientSession() as client:
            url = gate.make_url("/ws/" + config["token"])
            # Five devices sharing one router remain valid; reserve BEFORE the
            # asynchronous upstream handshake so simultaneous opens cannot race.
            peers = await asyncio.gather(*(client.ws_connect(url) for _ in range(8)))
            try:
                await client.ws_connect(url, headers={"X-Forwarded-For": "192.0.2.99"})
                raise AssertionError("Per-IP concurrency bypassed with forged header")
            except WSServerHandshakeError as error:
                assert error.status == 429
            for index, peer in enumerate(peers):
                await peer.send_str(envelope("list_rooms", 1, content_version="security-test"))
                value = json.loads((await peer.receive(timeout=2)).data)
                assert value["type"] == ("list_rooms" if index < 6 else "error")
            for peer in peers:
                await peer.close()
            async with client.ws_connect(url) as socket:
                await socket.send_str(envelope("list_rooms", 2, content_version="security-test"))
                assert json.loads((await socket.receive(timeout=2)).data)["payload"]["reason"] == "rate_limited", "Reconnect cannot refill action budget"
                await socket.send_str(envelope())
                assert (await socket.receive(timeout=2)).data == envelope(), "Denied action does not break relay"
        async with TestServer(gateway.make_app(config)) as gate, ClientSession() as client:
            url = gate.make_url("/ws/" + config["token"])
            async with client.ws_connect(url) as socket:
                count = len(received)
                for request in range(1, 14):
                    await socket.send_str(envelope("join_room", request, code="UNKNOWN"))
                    value = json.loads((await socket.receive(timeout=2)).data)
                    assert value["type"] == ("join_room" if request <= 12 else "error")
                assert len(received) == count + 12, "Code attempts blocked before backend work"
                # Flood control counts WebSocket control frames as well as JSON.
                for _ in range(220):
                    await socket.pong(b"unsolicited")
                assert (await socket.receive(timeout=2)).type in (WSMsgType.CLOSE, WSMsgType.CLOSED)
        async with TestServer(gateway.make_app(config)) as gate, ClientSession() as client:
            count = len(received)
            for bad in ("[]", envelope("relay", x=float("nan")), envelope("relay")[:-1] + ',"protocol":2}'):
                async with client.ws_connect(gate.make_url("/ws/" + config["token"])) as socket:
                    await socket.send_str(bad)
                    assert (await socket.receive(timeout=2)).type in (WSMsgType.CLOSE, WSMsgType.CLOSED)
            assert len(received) == count, "Malformed messages never reach backend"
            for index in range(11):
                result = await client.get(gate.make_url("/ws/wrong"), headers={"X-Forwarded-For": f"192.0.2.{index}"})
                assert result.status == (404 if index < 9 else 429), "Bad-token attempts are rate limited too"
                await result.release()
    print("WSS_GATEWAY_PASS: bounded/refilling IP budgets, reconnect/header bypass, 8 concurrent devices, request/frame flood, strict JSON, cleanup and Ping/Pong")


asyncio.run(run())
