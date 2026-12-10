extends "res://test/core/network/signaling_server_test.gd"
## Server-only credentials are not part of the embedded LAN dependency.
func run() -> void:
	var issuer := preload("res://0-src/server/turn_credentials.gd").new()
	issuer.secret = "test-only-secret-012345678901234567890"
	issuer.urls = ["turn:example.invalid:3478"]
	server = SERVER.new()
	server.ice_provider = issuer.issue
	root.add_child(server)
	check(server.start(29891, "127.0.0.1") == OK, "Start credential admission listener")
	var host := await connect_client()
	send(host, "create_room", {"content_version": "turn-test", "capacity": 4, "visibility": "private"})
	var room := await response(host, "room_joined")
	check(room.get("ice_servers", []).size() == 1, "Admission attaches TURN configuration")
	if room.has("ice_servers"):
		var issued: Dictionary = room.ice_servers[0]
		check(int(issued.username.get_slice(":", 0)) > Time.get_unix_time_from_system(), "Credential expires in the future")
		check(issued.username.ends_with(":" + room.session_id + ":1"), "Credential is scoped to session and peer")
		check(not JSON.stringify(room).contains(issuer.secret), "Shared secret never leaves server")
		var digest := Crypto.new().hmac_digest(HashingContext.HASH_SHA1, issuer.secret.to_utf8_buffer(), issued.username.to_utf8_buffer())
		check(issued.credential == Marshalls.raw_to_base64(digest), "Credential matches TURN REST HMAC")
		var guest := await connect_client()
		send(guest, "join_room", {"content_version": "turn-test", "code": room.code})
		var joined := await response(guest, "room_joined")
		check(joined.get("ice_servers", []).size() == 1, "Guest receives admission credentials")
		if joined.has("ice_servers"):
			check(joined.ice_servers[0].username.ends_with(":" + room.session_id + ":2"), "Guest has its own credential")
	server.stop()
	for socket in sockets: socket.close()
	print("TURN credentials: %d failure(s)" % failures)
	quit(failures)
