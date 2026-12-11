"""Check the cross-region login owner with independent real WebSockets."""
import asyncio
import importlib.util
from pathlib import Path
import sys

from aiohttp import ClientSession, WSMsgType
from aiohttp.test_utils import TestServer

path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[3] / "0-src/server/wss_gateway.py"
spec = importlib.util.spec_from_file_location("gateway", path)
gateway = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gateway)


async def run():
    config = dict(token="a"*40, expires=0, max_clients=1, account_sessions=True)
    async with TestServer(gateway.make_app(config)) as server, ClientSession() as client:
        url = server.make_url("/ws/" + config["token"] + "/account")
        async def enter(key):
            ws = await client.ws_connect(url)
            await ws.send_str(key)
            return ws, await ws.receive_str(timeout=2)

        first, second = await asyncio.gather(enter("c"*64), enter("c"*64))
        assert {first[1], second[1]} == {"allowed", "occupied"}
        owner, denied = (first[0], second[0]) if first[1] == "allowed" else (second[0], first[0])
        await denied.close()
        other, answer = await enter("e"*64)
        assert answer == "allowed"
        duplicate, answer = await enter("c"*64)
        assert answer == "occupied"
        await duplicate.close()
        east, south = "1" * 64, "2" * 64
        async def counts(socket):
            await socket.send_json({"type": "counts", "id": 1, "regions": [east, south]})
            reply = await socket.receive_json(timeout=2)
            assert reply["id"] == 1
            return list(reply["counts"].values())
        assert await owner.receive_str() == await other.receive_str() == "presence_ready"
        await owner.send_json({"type": "select", "region": east})
        assert await counts(owner) == [1, 0]
        await other.send_json({"type": "select", "region": east})
        await other.send_json({"type": "select", "region": east})
        assert await counts(other) == [2, 0]
        await owner.send_json({"type": "select", "region": south})
        assert await counts(owner) == [1, 1]
        await owner.close()
        replacement, answer = await enter("c"*64)
        assert answer == "allowed"
        assert await replacement.receive_str() == "presence_ready"
        assert await counts(replacement) == [1, 0]
        # Abrupt transport loss releases its claim as well.
        other._response.connection.transport.abort()
        await asyncio.sleep(.1)
        assert await counts(replacement) == [0, 0]
        await replacement.close()
        replacement, answer = await enter("e"*64)
        assert answer == "allowed"
        await replacement.close()
        async with client.ws_connect(url) as malformed:
            await malformed.send_str("not-a-digest")
            assert (await malformed.receive(timeout=2)).type == WSMsgType.CLOSE
    async with TestServer(gateway.make_app(dict(config, account_sessions=False))) as server, ClientSession() as client:
        assert (await client.get(server.make_url("/ws/" + config["token"] + "/account"))).status == 404
    print("Account WebSocket: simultaneous login, independent account, release, disconnect and opt-in passed")

asyncio.run(run())
