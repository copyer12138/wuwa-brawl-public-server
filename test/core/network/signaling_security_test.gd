extends "res://test/core/network/signaling_server_test.gd"

func run() -> void:
	var budget := {"budgets": {}}
	for _i in 6: check(SERVER._take_budget(budget, "join_room", 6, 0.2, 1000), "Allow join burst")
	check(not SERVER._take_budget(budget, "join_room", 6, 0.2, 5999), "No early refill")
	check(SERVER._take_budget(budget, "join_room", 6, 0.2, 6000), "Monotonic refill at boundary")
	check(not SERVER._take_budget(budget, "join_room", 6, 0.2, 6000), "Denied request never resets budget")
	check(not SERVER._bounded_json(('['.repeat(9) + '0' + ']'.repeat(9)).to_utf8_buffer()), "Bound JSON nesting before parser")
	check(SERVER._bounded_json(JSON.stringify({"sdp": '[[[[[[[[[[ \\"'}).to_utf8_buffer()), "Do not count escaped string brackets")
	server = SERVER.new()
	root.add_child(server)
	check(server.start(29891, "127.0.0.1") == OK, "Start security listener")
	var host := await connect_client()
	send(host, "create_room", {"content_version": "security-test", "visibility": "public", "capacity": 5})
	var room := await response(host, "room_joined")
	if room.is_empty(): quit(1); return
	var session: String = room.session_id
	var guests: Array[WebSocketPeer] = []
	for i in 4:
		var guest := await connect_client()
		guests.append(guest)
		send(guest, "join_room", {"content_version": "security-test", "room_id": session})
		check((await response(guest, "room_joined")).get("local_peer_id") == i + 2, "Five-member admission remains available")
	# A realistic simultaneous host negotiation burst must not hit relay quotas.
	for i in 4:
		send(host, "relay", {"session_id": session, "to_peer_id": i + 2, "data": {"kind": "description", "type": "offer", "sdp": "v=0\r\n"}}, false)
		for candidate in 20:
			send(host, "relay", {"session_id": session, "to_peer_id": i + 2, "data": {"kind": "candidate", "mid": "0", "index": 0, "candidate": "candidate:%d" % candidate}}, false)
	await pump(0.2)
	for guest in guests:
		var relays := 0
		while guest.get_available_packet_count():
			var message: Dictionary = JSON.parse_string(guest.get_packet().get_string_from_utf8())
			if message.type == "relay": relays += 1
		check(relays == 21, "All four guests receive bounded SDP/ICE burst")
	var attacker := await connect_client()
	for _i in 6:
		send(attacker, "join_room", {"content_version": "security-test", "code": "WRONG"})
		check((await response(attacker, "error")).get("reason") == "room_not_found", "Failed attempts consume join budget")
	send(attacker, "join_room", {"content_version": "security-test", "code": "WRONG"})
	check((await response(attacker, "error")).get("reason") == "rate_limited", "Code guessing limited")
	for _i in 4:
		send(attacker, "list_rooms", {"content_version": "security-test"})
		check((await response(attacker, "rooms")).get("rooms", []).size() == 1, "Independent list burst allowed")
	send(attacker, "list_rooms", {"content_version": "security-test", "measure_latency": true})
	check((await response(attacker, "error")).get("reason") == "rate_limited", "Directory fanout limited before probes")
	check(server._directory_waiters.is_empty(), "Rejected refresh allocates no pending probes")
	# Malicious answer direction/extra data never forwarded to a victim.
	send(guests[0], "relay", {"session_id": session, "to_peer_id": 1, "data": {"kind": "description", "type": "offer", "sdp": "v=0"}}, false)
	check((await response(host, "relay")).is_empty(), "Client cannot send an offer as host")
	for _i in 25:
		send(guests[0], "relay", {"session_id": session, "to_peer_id": 1, "data": {"kind": "description", "type": "answer", "sdp": "v=0"}}, false)
	await pump(0.2)
	check(server.rooms[session].members.size() == 4, "SDP flood drops only abusive connection from service")
	check(server.rooms.has(session), "Service does not accidentally remove a different host")
	var malformed := await connect_client()
	malformed.send_text(JSON.stringify({"protocol": 2, "type": "leave_room", "request_id": false, "payload": {}}))
	await pump(0.2)
	check(malformed.get_ready_state() != WebSocketPeer.STATE_OPEN, "Boolean request IDs rejected")
	var nested := await connect_client()
	nested.send_text('{"protocol":2,"type":"relay","request_id":0,"payload":{"x":' + '['.repeat(9) + '0' + ']'.repeat(9) + '}}')
	await pump(0.2)
	check(nested.get_ready_state() != WebSocketPeer.STATE_OPEN, "Deep JSON rejected by native endpoint")
	server.stop()
	check(server.clients.is_empty() and server.rooms.is_empty(), "Stop clears membership and rate state")
	for socket in sockets: socket.close()
	print("Signaling security: %d failure(s)" % failures)
	quit(failures)
