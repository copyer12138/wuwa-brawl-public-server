extends RefCounted
## Server-only TURN REST credentials. The shared secret never leaves this process.
var secret := ""
var urls: Array = []
var lifetime := 43200

func load_config(path: String) -> Error:
	var parsed: Variant = JSON.parse_string(FileAccess.get_file_as_string(path))
	if not parsed is Dictionary or not parsed.get("secret") is String or parsed.secret.length() < 32:
		return ERR_INVALID_DATA
	var candidates: Variant = parsed.get("urls")
	if not preload("res://0-src/core/network/ice_configuration.gd").is_valid([
		{"urls": candidates, "username": "validation", "credential": "validation"}]): return ERR_INVALID_DATA
	if not candidates is Array: return ERR_INVALID_DATA
	secret = parsed.secret
	urls = candidates.duplicate()
	return OK

func issue(session: String, peer: int) -> Array:
	var username := "%d:%s:%d" % [int(Time.get_unix_time_from_system()) + lifetime, session, peer]
	var digest := Crypto.new().hmac_digest(HashingContext.HASH_SHA1, secret.to_utf8_buffer(), username.to_utf8_buffer())
	return [{"urls": urls.duplicate(), "username": username, "credential": Marshalls.raw_to_base64(digest)}]
