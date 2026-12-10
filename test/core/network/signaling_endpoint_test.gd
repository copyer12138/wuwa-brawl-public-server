extends SceneTree
## Opt-in smoke test against a separately deployed server. Never starts a server.
var sockets: Array[WebSocketPeer] = []
var inbox: Dictionary = {}
var sequence := 0
var failures := 0
var endpoint := ""

func _initialize() -> void:
	call_deferred("run")

func check(ok: bool, message: String) -> bool:
	if not ok:
		failures += 1
		push_error(message)
	return ok

func pump() -> void:
	for socket in sockets:
		socket.poll()
		while socket.get_available_packet_count() > 0:
			var parsed: Variant = JSON.parse_string(socket.get_packet().get_string_from_utf8())
			if parsed is Dictionary: inbox[socket].append(parsed)
	await process_frame

func connect_client() -> WebSocketPeer:
	var socket := WebSocketPeer.new()
	sockets.append(socket)
	inbox[socket] = []
	if not check(socket.connect_to_url(endpoint) == OK, "Start WebSocket connection"): return socket
	var deadline := Time.get_ticks_msec() + 8000
	while socket.get_ready_state() != WebSocketPeer.STATE_OPEN and Time.get_ticks_msec() < deadline:
		await pump()
		if socket.get_ready_state() == WebSocketPeer.STATE_CLOSED: break
	check(socket.get_ready_state() == WebSocketPeer.STATE_OPEN, "Remote WebSocket handshake completes")
	return socket

func send(socket: WebSocketPeer, kind: String, body: Dictionary) -> void:
	sequence += 1
	check(socket.send_text(JSON.stringify({"protocol": 2, "type": kind,
		"request_id": sequence, "payload": body})) == OK, "Send request")

func receive(socket: WebSocketPeer, kind: String, request_id := 0) -> Dictionary:
	var deadline := Time.get_ticks_msec() + 8000
	while Time.get_ticks_msec() < deadline:
		await pump()
		for i in inbox[socket].size():
			var message: Dictionary = inbox[socket][i]
			if message.get("type") == kind and int(message.get("request_id", -1)) == request_id:
				inbox[socket].remove_at(i)
				return message.get("payload", {})
		if socket.get_ready_state() == WebSocketPeer.STATE_CLOSED: break
	check(false, "Timed out receiving " + kind)
	return {}

func run() -> void:
	var args := OS.get_cmdline_user_args()
	if args.size() != 1 or not (args[0].begins_with("ws://") or args[0].begins_with("wss://")):
		push_error("Usage: -- ws[s]://HOST:PORT")
		quit(1)
		return
	endpoint = args[0]
	var host := await connect_client()
	var guest := await connect_client()
	if failures > 0: finish(); return
	var version := "endpoint-probe-" + str(Time.get_ticks_usec())
	send(host, "create_room", {"content_version": version, "capacity": 4, "visibility": "private"})
	var room := await receive(host, "room_joined", sequence)
	if not check(room.get("local_peer_id") == 1 and room.has("code"), "Remote host gets a real room"):
		finish(); return
	send(guest, "list_rooms", {"content_version": version})
	check((await receive(guest, "rooms", sequence)).get("rooms") == [], "Private room stays out of the directory")
	send(guest, "join_room", {"content_version": version, "code": room.code})
	var joined := await receive(guest, "room_joined", sequence)
	check(joined.get("local_peer_id") == 2 and joined.get("session_id") == room.session_id, "Remote code admission works")
	check((await receive(host, "peer_joined")).get("peer_id") == 2, "Host receives member notification")
	host.close()
	check((await receive(guest, "room_closed")).get("session_id") == room.session_id, "Host disconnection closes only this test room")
	finish()

func finish() -> void:
	for socket in sockets: socket.close()
	for _i in 5: await pump()
	print("SIGNALING_ENDPOINT_PASS failures=%d" % failures)
	quit(0 if failures == 0 else 1)
