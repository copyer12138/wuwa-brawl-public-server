"""Regional list snapshots, routing and live reservation pressure."""
import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "0-src/server"))
from region_directory import Directory


async def run():
    node = {"id": "A", "player_url": "wss://example.invalid"}
    directory = Directory({"A": node})
    state = {"id": "A", "content_version": "v1", "rooms": [], "limit": 1, "pressure": 0}
    ops = []

    async def call(_node, op, **_body):
        ops.append(op)
        await asyncio.sleep(0)
        if op == "status":
            return "region_status", dict(state)
        return "error", {"reason": "service_full"}

    directory.call = AsyncMock(side_effect=call)
    listing = {"content_version": "v1"}
    create = dict(listing, region_routing=1, name="test", visibility="private", capacity=4)
    reads = await asyncio.gather(*(directory.handle("list_rooms", listing) for _ in range(3)))
    assert all(result == ("rooms", {"rooms": [], "can_create_room": True}) for result in reads)
    assert ops == ["status"]
    await directory.handle("list_rooms", listing)
    assert ops == ["status"], "Repeated listings share a completed snapshot"
    state["pressure"] = 1
    assert await directory.handle("create_room", create) == ("error", {"reason": "region_full"})
    assert ops == ["status", "status"], "Creation bypasses a cached vacancy"
    assert not (await directory.handle("list_rooms", listing))[1]["can_create_room"]
    state["pressure"] = 0
    directory.list_cache_until = 0
    assert (await directory.handle("list_rooms", listing))[1]["can_create_room"]
    assert await directory.handle("create_room", create) == ("error", {"reason": "region_full"})
    assert ops[-2:] == ["status", "reserve"], "Node reservation can reject after a fresh status"
    await directory.handle("list_rooms", listing)
    assert ops[-1] == "status", "Recheck after a reservation attempt"
    await directory.handle("join_room", dict(listing, region_routing=1, code="1000000"))
    assert ops[-2:] == ["status", "status"], "Join also bypasses completed snapshots"


if __name__ == "__main__":
    asyncio.run(run())
    print("PASS regional list caching and live admission")
