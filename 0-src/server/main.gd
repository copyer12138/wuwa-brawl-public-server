extends SceneTree
## Explicit headless server entry; no autostart or public cloud deployment.
var turn_credentials: RefCounted
var _stats_failed := false
func _initialize() -> void:
	call_deferred("run")

func run() -> void:
	var args := OS.get_cmdline_user_args()
	if args.size() > 2 or (args.size() > 0 and not args[0].is_valid_int()):
		push_error("Usage: -- PORT [BIND_IP]")
		quit(1)
		return
	var port := int(args[0]) if args.size() > 0 else 8080
	var bind_address := args[1] if args.size() > 1 else "127.0.0.1"
	if port < 1 or port > 65535 or not bind_address.is_valid_ip_address():
		push_error("Invalid listen port or bind IP")
		quit(1)
		return
	var server := preload("res://0-src/core/network/signaling/signaling_server.gd").new()
	var turn_path := OS.get_environment("WUWA_TURN_CONFIG")
	if not turn_path.is_empty():
		turn_credentials = preload("res://0-src/server/turn_credentials.gd").new()
		if turn_credentials.load_config(turn_path) != OK:
			push_error("Invalid server-only TURN configuration")
			server.free()
			quit(1)
			return
		server.ice_provider = turn_credentials.issue
	root.add_child(server)
	var error := server.start(port, bind_address)
	if error != OK:
		push_error("Cannot listen: " + error_string(error))
		quit(1)
	else:
		print("SIGNALING_READY bind=%s port=%d (trusted LAN only)" % [bind_address, port])
		var stats_path := OS.get_environment("WUWA_ROOM_STATS")
		if not stats_path.is_empty():
			var timer := Timer.new()
			server.add_child(timer)
			timer.timeout.connect(_write_room_stats.bind(server, stats_path))
			timer.start(1.0)
			_write_room_stats(server, stats_path)

func _write_room_stats(server: Node, path: String) -> void:
	var rooms := {}
	for session: String in server.rooms:
		var room: Dictionary = server.rooms[session]
		rooms[session.sha256_text().left(16)] = {"phase": room.phase, "members": room.members.size()}
	var file := FileAccess.open(path + ".tmp", FileAccess.WRITE)
	var error := FileAccess.get_open_error()
	if file:
		file.store_line(JSON.stringify({"at": Time.get_unix_time_from_system(), "connections": server.clients.size(), "rooms": rooms}))
		file.flush()
		error = file.get_error()
		file.close()
		if error == OK:
			error = DirAccess.rename_absolute(path + ".tmp", path)
	if error != OK and not _stats_failed:
		push_warning("Room statistics snapshot unavailable, error %d" % error)
	_stats_failed = error != OK
