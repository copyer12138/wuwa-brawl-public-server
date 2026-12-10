extends RefCounted
## Shared directory metadata validation. Empty return means invalid, never default.
const DEFAULT := "一起来玩"
const MAX_LENGTH := 16

static func parse(value: Variant) -> String:
	if not value is String or value.length() > 64:
		return ""
	var text: String = value.strip_edges()
	if text.is_empty():
		return DEFAULT
	if text.length() > MAX_LENGTH:
		return ""
	for index in text.length():
		var code := text.unicode_at(index)
		if code < 32 or (code >= 127 and code <= 159) or code in [0x2028, 0x2029]:
			return ""
	return text
