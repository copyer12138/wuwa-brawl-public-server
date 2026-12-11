extends Node
## Bounded, in-memory protocol v2 service. No game state or MultiplayerPeer.
## Embedded for trusted LAN tests; can also run under a headless Godot process.
const PROTOCOL := 2
const ROOM_NAME := preload("res://0-src/core/network/room_name.gd")
const MAX_CLIENTS := 64
const MAX_MESSAGE := 65536
const REQUEST_LIMITS := {"list_rooms": [4.0, 0.5], "create_room": [3.0, 1.0 / 15.0], "join_room": [6.0, 0.2]}
const MESSAGE_TYPES := ["list_rooms", "create_room", "join_room", "latency_echo", "leave_room", "room_status", "reject_peer", "relay"]
const ROOM_END_REASONS := ["host_disconnected", "participant_disconnected", "peer_ready_timeout", "rtc_connection_failed", "invalid_rtc_signal"]
var listener := TCPServer.new()
var clients: Dictionary = {}
var rooms: Dictionary = {}
var port := 0
## Optional server-side admission credentials; LAN does not configure a provider.
var ice_provider: Callable
var _sequence := 0
var discovery: PacketPeerUDP
var _discovery_window := 0
var _discovery_count := 0
var _latency_probes: Dictionary = {}
var _directory_waiters: Dictionary = {}

func enable_discovery() -> Error:
	if discovery != null: return OK
	var socket := PacketPeerUDP.new()
	var error := socket.bind(29760, "0.0.0.0", 8192)
	if error == OK: discovery = socket
	return error

func start(listen_port := 8080, bind_address := "0.0.0.0") -> Error:
	if listener.is_listening(): return ERR_ALREADY_IN_USE
	if listen_port < 1 or listen_port > 65535: return ERR_INVALID_PARAMETER
	var error := listener.listen(listen_port, bind_address)
	if error == OK:
		port = listen_port
		process_mode = Node.PROCESS_MODE_ALWAYS
	return error

func stop() -> void:
	if discovery != null: discovery.close()
	discovery = null
	listener.stop()
	for id in clients.keys(): _drop(id)
	rooms.clear()
	_latency_probes.clear()
	_directory_waiters.clear()
	port = 0

func _exit_tree() -> void:
	stop()

func _process(_delta: float) -> void:
	var now := Time.get_ticks_msec()
	if discovery != null:
		if now - _discovery_window >= 1000:
			_discovery_window = now
			_discovery_count = 0
		for _i in 16:
			if discovery.get_available_packet_count() == 0: break
			var packet := discovery.get_packet()
			var ip := discovery.get_packet_ip()
			var reply_port := discovery.get_packet_port()
			_discovery_count += 1
			if packet.size() > 512 or _discovery_count > 64: continue
			var query: Variant = JSON.parse_string(packet.get_string_from_utf8())
			if not query is Dictionary or query.get("magic") != "wuwa-lan-discovery-v1" or not _text(query.get("nonce"), 32): continue
			discovery.set_dest_address(ip, reply_port)
			discovery.put_packet(JSON.stringify({"magic": "wuwa-lan-discovery-v1", "nonce": query.nonce, "port": port}).to_utf8_buffer())
	for _i in 8:
		if not listener.is_connection_available(): break
		var stream := listener.take_connection()
		if clients.size() >= MAX_CLIENTS:
			stream.disconnect_from_host()
			continue
		var socket := WebSocketPeer.new()
		socket.inbound_buffer_size = MAX_MESSAGE * 8
		socket.outbound_buffer_size = MAX_MESSAGE * 8
		socket.max_queued_packets = 256
		socket.heartbeat_interval = 5.0
		if socket.accept_stream(stream) != OK: continue
		_sequence += 1
		clients[_sequence] = {"socket": socket, "session": "", "peer": 0,
			"request": 0, "born": now, "window": now, "count": 0, "bytes": 0, "budgets": {}}
	for id in clients.keys():
		if not clients.has(id): continue
		var client: Dictionary = clients[id]
		var socket: WebSocketPeer = client.socket
		socket.poll()
		var state := socket.get_ready_state()
		if state == WebSocketPeer.STATE_CLOSED or (state != WebSocketPeer.STATE_OPEN and now - int(client.born) > 10000):
			_drop(id)
			continue
		if state != WebSocketPeer.STATE_OPEN: continue
		if now - int(client.window) >= 1000:
			client.window = now
			client.count = 0
			client.bytes = 0
		for _i in 32:
			if not clients.has(id) or socket.get_available_packet_count() == 0: break
			var packet := socket.get_packet()
			client.count += 1
			client.bytes += packet.size()
			if not socket.was_string_packet() or packet.size() > MAX_MESSAGE or client.count > 192 or client.bytes > MAX_MESSAGE * 8:
				_drop(id)
				break
			if not _bounded_json(packet):
				_drop(id)
				break
			var parsed: Variant = JSON.parse_string(packet.get_string_from_utf8())
			if not parsed is Dictionary:
				_drop(id)
				break
			_receive(id, parsed)
	_finish_directories(now)

func _receive(id: int, message: Dictionary) -> void:
	if not clients.has(id): return
	var request := _integer(message.get("request_id"))
	if message.size() != 4 or _integer(message.get("protocol")) != PROTOCOL or request < 0 or not message.get("payload") is Dictionary or not message.get("type") is String:
		_drop(id)
		return
	if message.payload.size() > 8 or message.type not in MESSAGE_TYPES or (message.type in REQUEST_LIMITS) != (request > 0):
		_drop(id)
		return
	var client: Dictionary = clients[id]
	var body: Dictionary = message.payload
	var kind: String = message.type
	if kind == "latency_echo":
		var probe: Dictionary = _latency_probes.get(id, {})
		if request == 0 and not probe.is_empty() and body.get("nonce") == probe.nonce and probe.rtt < 0 and Time.get_ticks_msec() - int(probe.started) <= 1500:
			probe.rtt = maxi(1, Time.get_ticks_msec() - int(probe.started))
		return
	if kind in ["list_rooms", "create_room", "join_room"]:
		if request <= int(client.request):
			_drop(id) # Replays cannot allocate a second room or reservation.
			return
		client.request = request
		var limit: Array = REQUEST_LIMITS[kind]
		if not _take_budget(client, kind, limit[0], limit[1], Time.get_ticks_msec()):
			_error(id, request, "rate_limited")
			return
		if not _text(body.get("content_version"), 128):
			_error(id, request, "protocol_mismatch")
			return
		if not str(client.session).is_empty():
			_error(id, request, "room_busy")
			return
		_directory_waiters.erase(id)
		match kind:
			"list_rooms":
				if body.has("measure_latency") and not body.measure_latency is bool:
					_error(id, request, "invalid_room_configuration")
					return
				var entries := directory_entries(body.content_version, body)
				if body.get("measure_latency") == true and not entries.is_empty():
					_begin_directory(id, request, entries.keys(), body.get("include_active") == true)
				else:
					_send(id, "rooms", {"rooms": entries.values()}, request)
			"create_room": _create(id, request, body)
			"join_room": _join(id, request, body)
		return
	if request != 0 or not _text(body.get("session_id"), 128) or body.session_id != client.session or not rooms.has(client.session):
		return # Stale messages cannot affect a replacement room.
	var room: Dictionary = rooms[client.session]
	match kind:
		"leave_room":
			# Only the host may explain why the whole room is ending.
			var reason: String = body.reason if client.peer == 1 and body.get("reason") in ROOM_END_REASONS else "host_disconnected"
			_leave(id, reason)
		"room_status":
			if client.peer != 1 or body.get("phase") not in ["selection", "loading", "playing", "results"]: return
			if not _take_budget(client, "status", 16, 4, Time.get_ticks_msec()):
				_drop(id)
				return
			var capacity := _integer(body.get("capacity"))
			if capacity not in [4, 5] or capacity < room.members.size(): return
			if capacity != room.capacity and (room.phase != "selection" or body.phase != "selection"): return
			room.capacity = capacity
			room.phase = body.phase
		"reject_peer":
			var peer := _integer(body.get("peer_id"))
			if client.peer == 1 and peer > 1 and room.members.has(peer):
				var target: int = room.members[peer]
				_send(target, "peer_left", {"session_id": room.session, "peer_id": peer})
				_leave(target)
		"relay":
			var peer := _integer(body.get("to_peer_id"))
			if peer == client.peer or not room.members.has(peer) or (client.peer != 1 and peer != 1): return
			if not _valid_signal(body.get("data"), client.peer == 1): return
			# A host negotiates with up to four peers at once; allow that burst,
			# but never let repeated SDP/ICE continuously flood another member.
			var description: bool = body.data.kind == "description"
			if not _take_budget(client, "sdp" if description else "ice", 16 if description else 128, 2 if description else 32, Time.get_ticks_msec()):
				_drop(id)
				return
			_send(room.members[peer], "relay", {"session_id": room.session, "from_peer_id": client.peer, "data": body.data})

func _probe_latency(id: int) -> void:
	var now := Time.get_ticks_msec()
	if _latency_probes.has(id):
		var previous: Dictionary = _latency_probes[id]
		var age := now - int(previous.started)
		# Reuse successful samples and active probes, never a timed-out failure.
		if age < (2000 if previous.rtt >= 0 else 1500): return
	var nonce := Crypto.new().generate_random_bytes(8).hex_encode()
	_latency_probes[id] = {"nonce": nonce, "started": now, "rtt": -1}
	_send(id, "latency_probe", {"nonce": nonce})

func directory_entries(version: String, options: Dictionary) -> Dictionary:
	var entries := {}
	for room: Dictionary in rooms.values():
		if room.version != version or (room.phase != "selection" and options.get("include_active") != true):
			continue
		if room.visibility == "private" and options.get("include_private") != true:
			continue
		entries[room.session] = _directory_summary(room)
	return entries

func _directory_summary(room: Dictionary) -> Dictionary:
	# Private entries only need a stable display ID. Keep the session and invite code in the room.
	var display_id: String = room.session if room.visibility == "public" else room.session.sha256_text()
	return {"room_id": display_id, "name": room.name, "players": room.members.size(),
		"capacity": room.capacity, "visibility": room.visibility, "content_version": room.version, "phase": room.phase}

func _begin_directory(id: int, request: int, sessions: Array, include_active: bool) -> void:
	_probe_latency(id)
	for session in sessions:
		var room: Dictionary = rooms[session]
		if room.visibility == "public" and room.phase == "selection": _probe_latency(room.members[1])
	_directory_waiters[id] = {"request": request, "sessions": sessions, "include_active": include_active, "deadline": Time.get_ticks_msec() + 1500}

func _finish_directories(now: int) -> void:
	for id in _directory_waiters.keys():
		if not clients.has(id):
			_directory_waiters.erase(id)
			continue
		var waiting: Dictionary = _directory_waiters[id]
		var viewer_rtt: int = _latency_probes.get(id, {}).get("rtt", -1)
		var pending := viewer_rtt < 0
		var result: Array = []
		for session in waiting.sessions:
			var current: Dictionary = rooms.get(session, {})
			if current.is_empty(): continue
			if current.phase != "selection" and not waiting.include_active: continue
			var measured := _directory_summary(current)
			result.append(measured)
			if current.phase != "selection" or current.visibility == "private": continue
			var host_rtt: int = _latency_probes.get(current.members[1], {}).get("rtt", -1)
			pending = pending or host_rtt < 0
			measured["latency_kind"] = "signaling_estimate"
			measured["ping"] = mini(9999, viewer_rtt + host_rtt) if viewer_rtt >= 0 and host_rtt >= 0 else -1
		if pending and now < int(waiting.deadline): continue
		_directory_waiters.erase(id)
		_send(id, "rooms", {"rooms": result}, waiting.request)

func _create(id: int, request: int, body: Dictionary) -> void:
	var name_ := ROOM_NAME.parse(body.get("name", ""))
	if name_.is_empty():
		_error(id, request, "invalid_room_name")
		return
	if _integer(body.get("capacity")) not in [4, 5] or body.get("visibility") not in ["public", "private"]:
		_error(id, request, "invalid_room_configuration")
		return
	if rooms.size() >= 32:
		_error(id, request, "service_full")
		return
	var session := Crypto.new().generate_random_bytes(16).hex_encode()
	var code := ""
	while code.is_empty() or _find_code(code) != "":
		code = _room_code_candidate(body.visibility)
	var room := {"session": session, "code": code, "version": body.content_version, "name": name_,
		"visibility": body.visibility, "capacity": int(body.capacity), "phase": "selection", "next_peer": 2, "members": {1: id}}
	rooms[session] = room
	clients[id].session = session
	clients[id].peer = 1
	_joined(id, request, room)

func _room_code_candidate(visibility: String) -> String:
	var random := Crypto.new().generate_random_bytes(4)
	if visibility == "private":
		return "%06d" % (random.decode_u32(0) % 1000000)
	return random.hex_encode().to_upper()

func _join(id: int, request: int, body: Dictionary) -> void:
	var session := ""
	if _text(body.get("code"), 16) and not body.has("room_id"):
		session = _find_code(body.code)
	elif _text(body.get("room_id"), 128) and not body.has("code"):
		session = body.room_id
	if not rooms.has(session) or (rooms[session].visibility == "private" and not body.has("code")):
		_error(id, request, "room_not_found")
		return
	var room: Dictionary = rooms[session]
	var reason := ""
	if room.version != body.content_version: reason = "protocol_mismatch"
	elif room.phase != "selection": reason = "room_locked"
	elif room.members.size() >= int(room.capacity): reason = "room_full"
	elif int(room.next_peer) >= 2147483647: reason = "room_full"
	if not reason.is_empty():
		_error(id, request, reason)
		return
	var peer: int = room.next_peer
	room.next_peer += 1
	room.members[peer] = id
	clients[id].session = session
	clients[id].peer = peer
	# Queue both admission messages before the next incoming relay can run.
	_joined(id, request, room)
	_broadcast(room, "peer_joined", {"session_id": session, "peer_id": peer}, id)

func _joined(id: int, request: int, room: Dictionary) -> void:
	var payload := {"room_id": room.session, "session_id": room.session, "local_peer_id": clients[id].peer,
		"host_peer_id": 1, "peers": room.members.keys(), "visibility": room.visibility, "code": room.code,
		"capacity": room.capacity, "content_version": room.version, "name": room.name}
	if ice_provider.is_valid(): payload["ice_servers"] = ice_provider.call(room.session, clients[id].peer)
	_send(id, "room_joined", payload, request)

func _leave(id: int, reason := "host_disconnected") -> void:
	if not clients.has(id): return
	var client: Dictionary = clients[id]
	var session: String = client.session
	var peer: int = client.peer
	client.session = ""
	client.peer = 0
	if not rooms.has(session): return
	var room: Dictionary = rooms[session]
	room.members.erase(peer)
	if peer == 1:
		_broadcast(room, "room_closed", {"session_id": session, "reason": reason})
		for member in room.members.values():
			if clients.has(member):
				clients[member].session = ""
				clients[member].peer = 0
		rooms.erase(session)
	else:
		_broadcast(room, "peer_left", {"session_id": session, "peer_id": peer})

func _drop(id: int) -> void:
	if not clients.has(id): return
	_latency_probes.erase(id)
	_directory_waiters.erase(id)
	_leave(id)
	clients[id].socket.close()
	clients.erase(id)

func _broadcast(room: Dictionary, kind: String, body: Dictionary, except_id := -1) -> void:
	for id in room.members.values():
		if id != except_id: _send(id, kind, body)

func _send(id: int, kind: String, body: Dictionary, request := 0) -> void:
	if not clients.has(id): return
	var socket: WebSocketPeer = clients[id].socket
	var text := JSON.stringify({"protocol": PROTOCOL, "type": kind, "request_id": request, "payload": body})
	if text.to_utf8_buffer().size() > MAX_MESSAGE or socket.send_text(text) != OK:
		# Defer to avoid mutating room membership during broadcasts.
		_drop.call_deferred(id)

func _error(id: int, request: int, reason: String) -> void:
	_send(id, "error", {"reason": reason}, request)

func _find_code(code: String) -> String:
	for room: Dictionary in rooms.values():
		if room.code == code: return room.session
	return ""

static func _integer(value: Variant) -> int:
	if not (value is int or value is float) or not is_finite(float(value)): return -1
	if value < 0 or value > 2147483647 or float(value) != floor(float(value)): return -1
	return int(value)

static func _text(value: Variant, limit: int) -> bool:
	return value is String and not value.is_empty() and value.length() <= limit

static func _take_budget(client: Dictionary, key: String, capacity: float, rate: float, now: int) -> bool:
	var budgets: Dictionary = client.budgets
	var bucket: Dictionary = budgets.get(key, {"tokens": capacity, "updated": now})
	bucket.tokens = minf(capacity, float(bucket.tokens) + maxf(0, now - int(bucket.updated)) * rate / 1000.0)
	bucket.updated = now
	budgets[key] = bucket
	if bucket.tokens < 1.0: return false
	bucket.tokens -= 1.0
	return true

static func _bounded_json(bytes: PackedByteArray) -> bool:
	var depth := 0
	var quoted := false
	var escaped := false
	for byte in bytes:
		if quoted:
			if escaped: escaped = false
			elif byte == 92: escaped = true
			elif byte == 34: quoted = false
		elif byte == 34: quoted = true
		elif byte == 91 or byte == 123:
			depth += 1
			if depth > 8: return false
		elif byte == 93 or byte == 125: depth -= 1
	return true # Syntax is checked by the JSON parser immediately afterwards.

static func _valid_signal(data: Variant, host: bool) -> bool:
	if not data is Dictionary: return false
	if data.get("kind") == "description":
		return data.size() == 3 and data.get("type") == ("offer" if host else "answer") and _text(data.get("sdp"), 65536)
	if data.get("kind") == "candidate":
		var index := _integer(data.get("index"))
		return data.size() == 4 and data.get("mid") is String and data.mid.length() <= 256 and index >= 0 and index <= 65535 and _text(data.get("candidate"), 4096)
	return false
