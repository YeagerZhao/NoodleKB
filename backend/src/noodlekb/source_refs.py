"""Fixed source identities and explicit reading positions, never access tokens."""
import re
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import UUID

from .errors import KnowledgeError

def invalid():
    return KnowledgeError("INVALID_SOURCE_REF", "来源引用或阅读位置无效。", 422)

def checked_location(location):
    if not isinstance(location, dict) or set(location) not in ({"page"}, {"line_start", "line_end"}):
        raise invalid()
    if any(type(v) is not int or v < 1 or v > 2147483647 for v in location.values()):
        raise invalid()
    if "line_start" in location and location["line_end"] < location["line_start"]:
        raise invalid()
    return dict(location)

def make_source_ref(file_id, revision_id, view_id, location):
    location = checked_location(location)
    return f"noodlekb://sources/{file_id}/revisions/{revision_id}/views/{view_id}?" + urlencode(location)

def parse_source_ref(value, location=None):
    try:
        if (not isinstance(value, str) or not 1 <= len(value) <= 1024
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)):
            raise ValueError
        uri = urlsplit(value)
        if (uri.scheme != "noodlekb" or uri.netloc != "sources" or uri.fragment
                or uri.username is not None or uri.password is not None):
            raise ValueError
        parts = uri.path.split("/")
        if len(parts) != 6 or parts[0] or parts[2] != "revisions" or parts[4] != "views":
            raise ValueError
        ids = [parts[i] for i in (1, 3, 5)]
        if any(str(UUID(v)) != v for v in ids):
            raise ValueError
        query = parse_qs(uri.query, keep_blank_values=True, strict_parsing=True)
        if any(len(v) != 1 or not re.fullmatch(r"[1-9][0-9]{0,9}", v[0]) for v in query.values()):
            raise ValueError
        default = checked_location({k: int(v[0]) for k, v in query.items()}) if query else None
    except (ValueError, TypeError, AttributeError):
        raise invalid() from None
    actual = checked_location(location) if location is not None else default
    if actual is None:
        raise KnowledgeError("READ_LOCATION_REQUIRED", "请指定来源引用内的页码或行范围。", 422)
    return dict(zip(("file_id", "revision_id", "view_id"), ids)) | actual
