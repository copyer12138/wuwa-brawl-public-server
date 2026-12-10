"""Integration fixture for coturn 4.6.x. Run in an isolated loopback namespace."""
import base64
import hashlib
import hmac
import os
import secrets
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if "room_turn_cleanup" not in sys.modules:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tool/network/linux"))
import room_turn_cleanup as gc

COOKIE = 0x2112A442
ADDR = ("127.0.0.1", 13478)

def field(kind, value):
    return struct.pack("!HH", kind, len(value)) + value + bytes((-len(value)) % 4)

class Player:
    def __init__(self, room, secret):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.connect(ADDR)
        self.sock.settimeout(1)
        self.name = f"{int(time.time())+600}:{room}:2".encode()
        self.password = base64.b64encode(hmac.digest(secret, self.name, "sha1"))
        self.auth = None
        self.realm = b""

    def exchange(self, kind, payload):
        transaction = os.urandom(12)
        def header(n):
            return struct.pack("!HHI",kind,n,COOKIE) + transaction
        if self.auth is not None:
            payload += field(6, self.name) + field(0x14, self.realm) + field(0x15, self.auth)
            key = hashlib.md5(self.name+b":"+self.realm+b":"+self.password).digest()
            payload += field(8,hmac.digest(key,header(len(payload)+24)+payload,"sha1"))
        self.sock.send(header(len(payload))+payload)
        result = self.sock.recv(4096)
        assert result[8:20]==transaction
        code, size = struct.unpack("!HH",result[:4])
        attrs = {}
        pos = 20
        while pos<20+size:
            tag, width = struct.unpack_from("!HH", result, pos)
            attrs[tag] = result[pos+4:pos+4+width]
            pos += 4 + ((width+3)//4)*4
        return code, attrs

    def allocate(self):
        args = field(0x19, bytes([17,0,0,0]))
        _, challenge = self.exchange(3,args)
        self.realm,self.auth = challenge[0x14], challenge[0x15]
        code,attrs = self.exchange(3,args)
        assert code == 0x103 and 0x16 in attrs

    def renew(self):
        return self.exchange(4,field(0x0d, struct.pack("!I",600)))[0]

def run(folder):
    password = secrets.token_hex(32).encode()
    salt = secrets.token_bytes(8)
    verifier = "$5$" + salt.hex() + "$" + hashlib.sha256(salt + password).hexdigest()
    key = secrets.token_hex(32).encode()
    conf = folder/'turn.conf'
    conf.write_text("\n".join(["listening-ip=127.0.0.1","relay-ip=127.0.0.1","listening-port=13478",
        "min-port=59160","max-port=59199","realm=test","fingerprint","use-auth-secret",
        "static-auth-secret="+key.decode(),"no-tls","no-dtls","cli-ip=127.0.0.1","cli-port=5766",
        "cli-password="+verifier,"relay-threads=1","log-file=stdout","simple-log",
        "userdb="+str(folder/'db'),"pidfile="+str(folder/'turn.pid')])+"\n")
    with subprocess.Popen(["/usr/bin/turnserver","-c",str(conf)],cwd=folder,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL) as server:
        players = []
        try:
            for _ in range(60):
                if server.poll() is not None: raise RuntimeError("isolated coturn failed to start")
                try:
                    with socket.create_connection(gc.CLI_ADDRESS,timeout=.2):break
                except OSError: time.sleep(.1)
            else: raise RuntimeError("isolated coturn not ready")
            seen, live, foreign = (secrets.token_hex(16) for _ in range(3))
            rooms = [seen, live, foreign]
            players = [Player(room,key) for room in rooms]
            for p in players: p.allocate()
            h=lambda r:hashlib.sha256(r.encode()).hexdigest()[:16]
            finished,count = gc.release(password,{h(seen),h(live)},lambda:{h(live)})
            assert count==1 and not finished,(count,finished)
            for _ in range(30):
                time.sleep(.1)
                finished,count = gc.release(password,{h(seen)},lambda:{h(live)})
                if finished=={h(seen)} and count==0:break
            else: raise RuntimeError("closed allocation still present")
            assert players[1].renew()==0x104 and players[2].renew()==0x104
            assert players[0].renew()!=0x104
            print("PASS real coturn: closed room reclaimed; live and unrelated allocations renewed")
        finally:
            for p in players: p.sock.close()
            server.terminate()

if __name__=="__main__":
    if {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise RuntimeError("Run the integration fixture in a loopback-only network namespace")
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp))
