extends RefCounted
## Validate deployment ICE data before passing it to the browser/native adapter.
static func is_valid(value: Variant) -> bool:
	if not value is Array or value.size() > 8: return false
	for entry in value:
		if not entry is Dictionary: return false
		var urls: Variant = entry.get("urls")
		if urls is String: urls = [urls]
		if not urls is Array or urls.is_empty() or urls.size() > 8: return false
		var needs_auth := false
		for url in urls:
			if not url is String or url.length() > 512 or url.contains("\n") or url.contains("\r"): return false
			var scheme: String = url.get_slice(":", 0)
			if scheme not in ["stun", "stuns", "turn", "turns"] or url.length() <= scheme.length() + 1: return false
			needs_auth = needs_auth or scheme in ["turn", "turns"]
		for key in ["username", "credential"]:
			var field: Variant = entry.get(key, "")
			if not field is String or field.length() > 512 or (needs_auth and field.is_empty()): return false
		for key in entry:
			if key not in ["urls", "username", "credential"]: return false
	return true

## Relay-only rooms cannot connect without at least one TURN URL.
static func has_relay(value: Variant) -> bool:
	if not is_valid(value): return false
	for entry in value:
		var urls: Variant = entry.urls
		if urls is String: urls = [urls]
		for url in urls:
			if url.get_slice(":", 0) in ["turn", "turns"]: return true
	return false
