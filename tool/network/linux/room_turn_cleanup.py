"""Release coturn allocations belonging to rooms this node has seen close."""
import hashlib
import json
import os
import re
import socket
import time
from pathlib import Path

STATS = Path("/run/wuwa-load-rooms/latest.json")
CLI_ADDRESS = ("127.0.0.1", 5766)
CLOSE_GRACE = 6
ROOM_HASH = re.compile(r"[a-f0-9]{16}")
ALLOCATION = re.compile(rb"(?m)^\s*\d+\) id=(\d{18}), user <\d{1,12}:([a-f0-9]{32}):\d{1,10}>:")
SESSION_ROW = re.compile(rb"(?m)^\s*\d+\) id=\d+, user <")
TOTAL = re.compile(rb"(?m)^\s*Total sessions: (\d+)\s*$")


def active_rooms():
    data = json.loads(STATS.read_bytes())
    rooms = data.get("rooms") if isinstance(data, dict) else None
    if (not isinstance(rooms, dict) or not all(ROOM_HASH.fullmatch(k) for k in rooms)
            or not isinstance(data.get("at"), (int, float)) or not 0 <= time.time() - data["at"] < 4):
        raise ValueError("missing or stale room snapshot")
    return set(rooms)


class ClosedRooms:
    def __init__(self):
        self.previous = set()
        self.retired = {}

    def observe(self, active, now):
        for room in self.previous - active:
            self.retired[room] = now
        for room in active:
            self.retired.pop(room, None)
        self.previous = active
        return {room for room, ended in self.retired.items() if now - ended >= CLOSE_GRACE}


def read_prompt(sock, prompt):
    data = bytearray()
    while data.rstrip(b"\r\n").rsplit(b"\n", 1)[-1] != prompt:
        chunk = sock.recv(8192)
        if not chunk or len(data) + len(chunk) > 512 * 1024:
            raise OSError("incomplete coturn command response")
        data.extend(chunk)
    return bytes(data)


def release(password, retired, read_active=active_rooms):
    with socket.create_connection(CLI_ADDRESS, timeout=2) as sock:
        read_prompt(sock, b"Enter password: ")
        sock.sendall(password + b"\r\n")
        read_prompt(sock, b"> ")
        sock.sendall(b"ps\r\n")
        sessions = read_prompt(sock, b"> ")
        total = TOTAL.search(sessions)
        if not total or len(SESSION_ROW.findall(sessions)) != int(total[1]):
            raise ValueError("incomplete coturn session listing")
        # A second fresh authoritative snapshot also protects against a stale first read.
        eligible = retired - read_active()
        found = set()
        count = 0
        for session_id, room in ALLOCATION.findall(sessions):
            room_hash = hashlib.sha256(room).hexdigest()[:16]
            if room_hash in eligible:
                sock.sendall(b"cs " + session_id + b"\r\n")
                read_prompt(sock, b"> ")
                found.add(room_hash)
                count += 1
    return eligible - found, count


def main():
    password = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "turn-password").read_bytes().strip()
    if not re.fullmatch(rb"[a-f0-9]{64}", password):
        raise ValueError("invalid local control credential")
    closed = ClosedRooms()
    last_error = -60.0
    while True:
        now = time.monotonic()
        try:
            retired = closed.observe(active_rooms(), now)
            if retired:
                finished, count = release(password, retired)
                for room in finished:
                    closed.retired.pop(room, None)
                if count:
                    print(f"Released {count} TURN allocations for closed rooms", flush=True)
        except (OSError, ValueError, TypeError) as exc:
            if now - last_error >= 60:
                print(f"Skipped cleanup: {type(exc).__name__}", flush=True)
                last_error = now
        time.sleep(2)


if __name__ == "__main__":
    main()
