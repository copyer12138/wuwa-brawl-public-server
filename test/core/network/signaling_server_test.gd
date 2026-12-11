extends SceneTree
const SERVER := preload("res://0-src/core/network/signaling/signaling_server.gd")
var server: Node
var failures := 0
var sockets: Array[WebSocketPeer] = []
var sequence := 0

func _initialize() -> void: call_deferred("run")
func check(value: bool, message: String) -> void:
	if not value:
		failures += 1
		push_error(message)
func pump(seconds := 0.08) -> void:
	var end := Time.get_ticks_msec() + int(seconds * 1000)
	while Time.get_ticks_msec() < end:
		for socket in sockets: socket.poll()
		await process_frame
func connect_client() -> WebSocketPeer:
	var socket := WebSocketPeer.new()
	sockets.append(socket)
	check(socket.connect_to_url("ws://127.0.0.1:29891") == OK, "Socket connects")
	await pump(0.15)
	check(socket.get_ready_state() == WebSocketPeer.STATE_OPEN, "WebSocket handshake completes")
	return socket
func send(socket: WebSocketPeer, kind: String, payload: Dictionary, request := true) -> void:
	sequence += 1
	socket.send_text(JSON.stringify({"protocol": 2, "type": kind, "request_id": sequence if request else 0, "payload": payload}))
func response(socket: WebSocketPeer, kind: String) -> Dictionary:
	await pump()
	while socket.get_available_packet_count():
		var msg: Dictionary = JSON.parse_string(socket.get_packet().get_string_from_utf8())
		if msg.type == kind: return msg.payload
	return {}
func run() -> void:
	server = SERVER.new()
	root.add_child(server)
	check(server.start(29891, "127.0.0.1") == OK, "Start actual signaling listener")
	var host := await connect_client()
	var guest := await connect_client()
	var third := await connect_client()
	send(host, "create_room", {"content_version": "test-v1", "capacity": 4, "visibility": "private"})
	var room := await response(host, "room_joined")
	check(not room.has("ice_servers"), "Default LAN service does not attach deployment credentials")
	check(room.get("local_peer_id") == 1, "Host is peer 1")
	if room.is_empty(): quit(1); return
	check(room.code.length() == 6 and room.code.is_valid_int() and room.code.left(1) in "0123456789",
		"Private invitations use six decimal digits")
	var session: String = room.session_id
	send(guest, "list_rooms", {"content_version": "test-v1"})
	check((await response(guest, "rooms")).get("rooms") == [], "Private rooms hidden")
	send(guest, "list_rooms", {"content_version": "test-v1", "include_private": true})
	var listed: Array = (await response(guest, "rooms")).get("rooms", [])
	check(listed.size() == 1 and listed[0].visibility == "private" and listed[0].name == room.name
		and listed[0].room_id != session and not listed[0].has("code"), "Private list rows contain display information only")
	send(guest, "join_room", {"content_version": "test-v1", "room_id": room.room_id})
	check((await response(guest, "error")).get("reason") == "room_not_found", "Cannot bypass private admission by room ID")
	send(guest, "join_room", {"content_version": "old-version", "code": room.code})
	check((await response(guest, "error")).get("reason") == "protocol_mismatch", "Reject incompatible content")
	send(guest, "join_room", {"content_version": "test-v1", "code": room.code})
	check((await response(guest, "room_joined")).get("local_peer_id") == 2, "Admit by code")
	check((await response(host, "peer_joined")).get("peer_id") == 2, "Host gets admission before SDP")
	send(guest, "room_status", {"session_id": session, "phase": "playing", "capacity": 5}, false)
	await pump()
	check(server.rooms[session].phase == "selection" and server.rooms[session].capacity == 4, "Client cannot lock or resize room")
	send(guest, "relay", {"session_id": session, "to_peer_id": 1, "from_peer_id": 99, "data": {"kind": "candidate", "mid": "0", "index": 0, "candidate": "candidate:test"}}, false)
	check((await response(host, "relay")).get("from_peer_id") == 2, "Server binds real sender")
	send(guest, "relay", {"session_id": session, "to_peer_id": 1, "data": {"kind": "damage", "amount": 100}}, false)
	check((await response(host, "relay")).is_empty(), "No gameplay data forwarded")
	send(host, "room_status", {"session_id": session, "phase": "playing", "capacity": 4}, false)
	await pump()
	send(third, "join_room", {"content_version": "test-v1", "code": room.code})
	check((await response(third, "error")).get("reason") == "room_locked", "Reject join during battle")
	send(guest, "leave_room", {"session_id": "stale"}, false)
	await pump()
	check(server.rooms[session].members.size() == 2, "Ignore stale session")
	send(host, "reject_peer", {"session_id": session, "peer_id": 2, "reason": "room_locked"}, false)
	check((await response(guest, "peer_left")).get("peer_id") == 2, "Removed client receives own removal")
	send(host, "room_status", {"session_id": session, "phase": "selection", "capacity": 4}, false)
	await pump()
	send(guest, "join_room", {"content_version": "test-v1", "code": room.code})
	check((await response(guest, "room_joined")).get("local_peer_id") == 3, "Never reuse peer IDs")
	host.close()
	await pump(0.2)
	check(not server.rooms.has(session), "Disconnect cleans host room")
	check(not (await response(guest, "room_closed")).is_empty(), "Guests notified of host loss")
	var new_host := await connect_client()
	var fourth := await connect_client()
	var fifth := await connect_client()
	var sixth := await connect_client()
	send(new_host, "create_room", {"content_version": "test-v1", "capacity": 4, "visibility": "public"})
	room = await response(new_host, "room_joined")
	check(not room.has("ice_servers"), "LAN admission needs no TURN credential provider")
	session = room.session_id
	for socket in [guest, third, fourth]:
		send(socket, "join_room", {"content_version": "test-v1", "room_id": room.room_id})
		check(not (await response(socket, "room_joined")).is_empty(), "Admit within four-member capacity")
	send(fifth, "join_room", {"content_version": "test-v1", "room_id": room.room_id})
	check((await response(fifth, "error")).get("reason") == "room_full", "Fifth member requires host capacity change")
	send(new_host, "room_status", {"session_id": session, "phase": "selection", "capacity": 5}, false)
	await pump()
	send(fifth, "join_room", {"content_version": "test-v1", "room_id": room.room_id})
	check((await response(fifth, "room_joined")).get("peers", []).size() == 5, "Optional fifth member admitted")
	send(new_host, "room_status", {"session_id": session, "phase": "selection", "capacity": 4}, false)
	await pump()
	check(server.rooms[session].capacity == 5, "Cannot shrink occupied fifth place")
	send(sixth, "join_room", {"content_version": "test-v1", "room_id": room.room_id})
	check((await response(sixth, "error")).get("reason") == "room_full", "Sixth member denied")
	send(guest, "relay", {"session_id": session, "to_peer_id": 3, "data": {"kind": "candidate", "mid": "0", "index": 0, "candidate": "candidate:test"}}, false)
	check((await response(third, "relay")).is_empty(), "Client-to-client signaling denied")
	# Only host lifecycle summaries can explain a whole-room termination.
	send(guest, "leave_room", {"session_id": session, "reason": "participant_disconnected"}, false)
	await pump()
	check(server.rooms.has(session) and server.rooms[session].members.size() == 4, "Client exit cannot impersonate a host room closure")
	send(new_host, "leave_room", {"session_id": session, "reason": "participant_disconnected"}, false)
	check((await response(third, "room_closed")).get("reason") == "participant_disconnected", "Host termination reason survives signaling delivery")
	check(not server.rooms.has(session), "Explained closure still releases the room")
	server.stop()
	for socket in sockets: socket.close()
	print("Signaling server: %d failure(s)" % failures)
	quit(failures)
