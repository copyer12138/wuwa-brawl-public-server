// Explicit remote-service probe. Stores only short-lived admission credentials
// in a caller-specified ignored file, never logs them or the access URL.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const https = require('node:https');

(async () => {
  const [input, output] = process.argv.slice(2);
  assert(input && output, 'Usage: node signaling_wss_test.cjs PRIVATE_WEB_CONFIG PRIVATE_TURN_OUTPUT');
  const config = JSON.parse(fs.readFileSync(input, 'utf8'));
  assert(config.signaling_url.startsWith('wss://') &&
    (config.expires === undefined || (Number.isSafeInteger(config.expires) && config.expires > Date.now() / 1000)));
  const denied = new URL(config.signaling_url.replace(/^wss:/, 'https:'));
  denied.pathname = '/ws/invalid-test-token';
  const status = await new Promise((resolve, reject) => {
    const request = https.get(denied, response => { response.resume(); resolve(response.statusCode); });
    request.setTimeout(10000, () => request.destroy(Error('TLS request timed out')));
    request.on('error', reject);
  });
  assert.equal(status, 404, 'Uninvited requests must be rejected with normal TLS validation enabled');
  const sockets = [];
  let sequence = 0;
  try {
    const host = await connect(), guest = await connect();
    const version = 'wss-probe-' + Date.now();
    const room = await request(host, 'create_room', { content_version: version, capacity: 4, visibility: 'private', name: '  私人切磋  ' }, 'room_joined');
    assert.equal(room.local_peer_id, 1);
    assert.equal(room.name, '私人切磋', 'Service must store the normalized private name');
    assert(room.ice_servers?.length > 0);
    const directory = await request(guest, 'list_rooms', { content_version: version }, 'rooms');
    assert.deepEqual(directory.rooms, []);
    const member = await request(guest, 'join_room', { content_version: version, code: room.code }, 'room_joined');
    assert.equal(member.local_peer_id, 2);
    assert.equal(member.session_id, room.session_id);
    assert.equal(member.name, room.name, 'Admitted guest sees the same room name');
    assert.equal((await receive(host, 'peer_joined', 0)).peer_id, 2);
    const expires = Math.min(...room.ice_servers.map(server => Number(server.username.split(':')[0])));
    assert(expires > Date.now() / 1000 && expires < Date.now() / 1000 + 86400);
    fs.writeFileSync(output, JSON.stringify({ expires, iceServers: room.ice_servers }), { mode: 0o600 });
    host.socket.close();
    assert.equal((await receive(guest, 'room_closed', 0)).session_id, room.session_id);
    const defaultRoom = await request(guest, 'create_room', { content_version: version, capacity: 4, visibility: 'public' }, 'room_joined');
    assert.equal(defaultRoom.name, '一起来玩', 'Legacy creation without name uses the default');
    const viewer = await connect();
    const publicRooms = await request(viewer, 'list_rooms', { content_version: version }, 'rooms');
    assert.equal(publicRooms.rooms.find(entry => entry.room_id === defaultRoom.room_id)?.name, '一起来玩');
    console.log('PUBLIC_WSS_PASS: trusted TLS, access gate, private room, admission credentials, disconnect cleanup');
  } finally { sockets.forEach(client => client.socket.close()); }

  async function connect() {
    const client = { socket: new WebSocket(config.signaling_url), inbox: [] };
    sockets.push(client);
    client.socket.addEventListener('message', event => client.inbox.push(JSON.parse(event.data)));
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => { client.socket.close(); reject(Error('WSS connection timed out')); }, 10000);
      client.socket.addEventListener('open', () => { clearTimeout(timer); resolve(); }, { once: true });
      client.socket.addEventListener('error', () => { clearTimeout(timer); reject(Error('WSS connection failed')); }, { once: true });
    });
    return client;
  }
  function request(client, type, payload, responseType) {
    const request_id = ++sequence;
    client.socket.send(JSON.stringify({ protocol: 2, type, request_id, payload }));
    return receive(client, responseType, request_id);
  }
  async function receive(client, type, id) {
    const deadline = Date.now() + 10000;
    while (Date.now() < deadline) {
      const index = client.inbox.findIndex(message => message.type === type && message.request_id === id);
      if (index >= 0) return client.inbox.splice(index, 1)[0].payload;
      if (client.inbox.some(message => message.type === 'error')) throw Error('Signaling rejected test request');
      await new Promise(resolve => setTimeout(resolve, 20));
    }
    throw Error('Timed out receiving ' + type);
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
