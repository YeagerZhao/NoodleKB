"""Immutable, owner-configured retrieval policies for authenticated MCP clients."""
from collections.abc import Mapping
from dataclasses import dataclass
import json
import re
from types import MappingProxyType

from .errors import KnowledgeError

PRESETS = frozenset({"fast", "enhanced"})

@dataclass(frozen=True)
class ClientProfile:
    allowed_presets: frozenset[str] = frozenset({"fast"})
    default_preset: str = "fast"
    allow_evidence_cloud: bool = False

DEFAULT_PROFILE = ClientProfile()

def parse_file_projects(raw):
    """A read grant alone never delegates file operations."""
    if isinstance(raw, str):
        def unique(pairs):
            if len(dict(pairs)) != len(pairs):
                raise ValueError("duplicate key")
            return dict(pairs)
        try:
            raw = json.loads(raw, object_pairs_hook=unique)
        except ValueError:
            raise ValueError("NOODLE_MCP_FILE_PROJECTS must be valid JSON with unique keys") from None
    if not isinstance(raw, Mapping):
        raise ValueError("NOODLE_MCP_FILE_PROJECTS must be an object")
    projects = {}
    for client, ids in raw.items():
        if (not isinstance(client, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", client)
                or not isinstance(ids, (list, frozenset)) or not ids
                or any(not isinstance(x, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,36}", x) for x in ids)):
            raise ValueError("Expected a client and a list of explicit MCP project IDs")
        projects[client] = frozenset(ids)
    return MappingProxyType(projects)

def parse_profiles(raw):
    if raw is None:
        raw = {}
    if isinstance(raw, str):
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("Duplicate MCP client profile key")
                result[key] = value
            return result
        try:
            raw = json.loads(raw, object_pairs_hook=unique)
        except (TypeError, ValueError):
            raise ValueError("NOODLE_MCP_CLIENT_PROFILES must be valid JSON with unique keys") from None
    if not isinstance(raw, Mapping):
        raise ValueError("MCP client profiles must be an object")
    profiles = {}
    for client, value in raw.items():
        # Settings is frozen; dataclasses.replace revalidates its frozen map.
        if isinstance(value, ClientProfile):
            value = {"allowed_presets": list(value.allowed_presets), "default_preset": value.default_preset, "allow_evidence_cloud": value.allow_evidence_cloud}
        if (not isinstance(client, str) or (client != "$owner" and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", client))
                or not isinstance(value, dict) or not {"allowed_presets", "default_preset"} <= set(value) or bool(set(value) - {"allowed_presets", "default_preset", "allow_evidence_cloud"})):
            raise ValueError("Invalid MCP client profile")
        allowed, default = value["allowed_presets"], value["default_preset"]
        if default == "local_bm25" or (isinstance(allowed, list) and "local_bm25" in allowed):
            raise ValueError("local_bm25 has been removed; configure fast/enhanced and explicitly authorize cloud access")
        if (not isinstance(allowed, list) or not allowed or any(not isinstance(p, str) or p not in PRESETS for p in allowed)
                or len(set(allowed)) != len(allowed) or not isinstance(default, str) or default not in allowed):
            raise ValueError("Invalid MCP preset permissions")
        if type(value.get("allow_evidence_cloud", False)) is not bool:
            raise ValueError("Invalid MCP evidence permission")
        profiles[client] = ClientProfile(frozenset(allowed), default, value.get("allow_evidence_cloud", False))
    return MappingProxyType(profiles)

def profile_for(app, actor, policy=None):
    # Web-managed clients use the same grant snapshot as tool discovery and retrieval.
    if policy is not None and not policy.get("static"):
        return (ClientProfile(PRESETS, "fast", True)
                if "enhanced" in policy["capabilities"] else DEFAULT_PROFILE)
    profiles = getattr(app.state, "mcp_profiles", {})
    return profiles.get("$owner" if actor.is_owner else actor.client_id, DEFAULT_PROFILE)

def select_preset(profile, requested):
    if requested is not None and requested not in {"fast", "enhanced"}:
        raise KnowledgeError("INVALID_SEARCH_PRESET", "preset仅支持fast或enhanced。", 422)
    selected = profile.default_preset if requested is None else requested
    if selected not in profile.allowed_presets:
        raise KnowledgeError("MCP_PRESET_NOT_ALLOWED", "该客户端未获准使用所选检索档位。", 403)
    return selected
