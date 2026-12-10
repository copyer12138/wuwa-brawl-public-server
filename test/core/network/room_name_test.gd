extends "res://test/core/network/signaling_server_test.gd"
## Real WebSocket round trips for per-room metadata, including legacy requests.
func run() -> void:
	server = SERVER.new()
	root.add_child(server)
	check(server.start(29891, "127.0.0.1") == OK, "Start name contract listener")
	var viewer := await connect_client()
	var public_rooms: Array = []
	for name_ in ["  海口切磋  ", "", "　 ", "一二三四五六七八九十一二三四五六"]:
		var host := await connect_client()
		send(host, "create_room", {"content_version":"names", "capacity":4, "visibility":"public", "name":name_})
		var joined := await response(host, "room_joined")
		if joined.is_empty():
			server.stop()
			quit(1)
			return
		var expected: String = "一起来玩" if name_.strip_edges().is_empty() else name_.strip_edges()
		check(joined.get("name") == expected, "Name is normalized in admission")
		public_rooms.append(joined)
	var private_host := await connect_client()
	send(private_host, "create_room", {"content_version":"names", "capacity":4, "visibility":"private", "name":"私人切磋"})
	var private_room := await response(private_host, "room_joined")
	if private_room.is_empty():
		server.stop()
		quit(1)
		return
	send(viewer, "list_rooms", {"content_version":"names"})
	var entries: Array = (await response(viewer, "rooms")).get("rooms", [])
	check(entries.size() == public_rooms.size(), "Private name stays out of public directory")
	for entry in entries:
		check(entry.name == server.rooms[entry.room_id].name, "Each directory entry uses its own stored name")
	send(viewer, "join_room", {"content_version":"names", "code":private_room.code})
	check((await response(viewer, "room_joined")).get("name") == "私人切磋", "Private guest receives admitted room name")
	var legacy_host := await connect_client()
	send(legacy_host, "create_room", {"content_version":"names", "capacity":4, "visibility":"public"})
	check((await response(legacy_host, "room_joined")).get("name") == "一起来玩", "Old clients without name use default")
	var room_count: int = server.rooms.size()
	for invalid in [null, false, 12, {}, "长".repeat(17), "房\n间", "房" + String.chr(127) + "间", "房" + String.chr(0x2028) + "间"]:
		var sender := await connect_client()
		send(sender, "create_room", {"content_version":"names", "capacity":4, "visibility":"public", "name":invalid})
		check((await response(sender, "error")).get("reason") == "invalid_room_name", "Server independently rejects invalid names")
	check(server.rooms.size() == room_count, "Rejected names allocate no rooms")
	server.stop()
	for socket in sockets: socket.close()
	server.free()
	print("Room name contract: %d failure(s)" % failures)
	quit(failures)
