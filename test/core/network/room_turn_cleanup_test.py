import hashlib
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tool/network/linux"))
import room_turn_cleanup as cleanup


class Console:
    def __init__(self, listing):
        self.listing = listing
        self.reply = None

    def __enter__(self):
        self.reply = b"TURN Server\r\nEnter password: \r\n"
        self.commands = []
        return self

    def __exit__(self, *args):
        pass

    def recv(self, size):
        result, self.reply = self.reply, b""
        return result

    def sendall(self, data):
        self.commands.append(data.rstrip())
        self.reply = self.listing + b"\r\n> " if data == b"ps\r\n" else b"\r\n> "


def hash_room(room):
    return hashlib.sha256(room.encode()).hexdigest()[:16]


class CleanupTest(unittest.TestCase):
    def test_only_observed_closed_rooms_after_grace(self):
        tracker = cleanup.ClosedRooms()
        tracker.observe({"a", "b"}, 10)
        self.assertEqual(tracker.observe({"b"}, 11), set())
        self.assertEqual(tracker.observe({"b"}, 16), set())
        self.assertEqual(tracker.observe({"b"}, 17), {"a"})
        self.assertEqual(tracker.observe({"a", "b"}, 18), set())

    def test_scoped_release_and_confirmation(self):
        dead, live, unknown = ("a"*32, "b"*32, "c"*32)
        listing = b"\n".join(
            f"  {i}) id={i:018d}, user <1999999999:{r}:2>:".encode()
            for i, r in enumerate([dead, live, unknown, "invalid"], 1)
        ) + b"\n  Total sessions: 4"
        console = Console(listing)
        with patch.object(cleanup.socket,"create_connection",return_value=console):
            done, count = cleanup.release(b"test", {hash_room(dead),hash_room(live),"gone"}, lambda: {hash_room(live)})
        self.assertEqual(console.commands, [b"test", b"ps", b"cs 000000000000000001"])
        self.assertEqual((done,count), ({"gone"},1))

    def test_invalid_snapshot_never_closes_allocations(self):
        console=Console(b"  Total sessions: 0")
        def stale():
            raise ValueError("stale")
        with patch.object(cleanup.socket,"create_connection",return_value=console):
            with self.assertRaises(ValueError):
                cleanup.release(b"test", {"room"}, stale)
        self.assertEqual(console.commands, [b"test",b"ps"])

    def test_partial_listing_is_retried_without_closing_sessions(self):
        room = "a" * 32
        console = Console(f"  1) id=000000000000000001, user <1999999999:{room}:1>:\n  Total sessions: 2".encode())
        with patch.object(cleanup.socket, "create_connection", return_value=console):
            with self.assertRaises(ValueError):
                cleanup.release(b"test", {hash_room(room)}, lambda: set())
        self.assertEqual(console.commands, [b"test", b"ps"])

    def test_snapshot_must_be_current_and_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            stats=Path(tmp)/"rooms"
            with patch.object(cleanup,"STATS",stats):
                old=time.time()-30
                for data in [{"at":old,"rooms":{}},{"at":time.time(),"rooms":{"bad":{}}},{}]:
                    stats.write_text(json.dumps(data))
                    with self.assertRaises(ValueError): cleanup.active_rooms()
                stats.write_text(json.dumps({"at":time.time(),"rooms":{hash_room("live"): {}}}))
                self.assertEqual(cleanup.active_rooms(),{hash_room("live")})


if __name__ == "__main__":
    unittest.main()
