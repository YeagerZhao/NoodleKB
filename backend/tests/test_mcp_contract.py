"""Pure single-search wire contract, immutable policies and fixed-position references."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
from uuid import UUID

from fastapi import FastAPI
from mcp.server.fastmcp.exceptions import ToolError
import pytest

from noodlekb.access import Actor, OWNER
from noodlekb.errors import KnowledgeError
from noodlekb.mcp_policy import parse_profiles, profile_for, select_preset
from noodlekb.mcp_server import create_mcp_app
from noodlekb.source_refs import make_source_ref, parse_source_ref
from noodlekb.settings import Settings

IDS = {key: str(UUID(int=i)) for i, key in enumerate(("file_id", "revision_id", "view_id"), 1)}


def test_only_search_and_removed_arguments_are_rejected():
    mcp, _ = create_mcp_app(FastAPI())
    tools = asyncio.run(mcp.list_tools())
    schemas = {tool.name: tool.inputSchema for tool in tools}
    assert set(schemas) == {"search"}
    assert set(schemas["search"]["properties"]) == {"query", "prefix", "preset"}
    assert all(schema["additionalProperties"] is False for schema in schemas.values())
    with pytest.raises(ToolError, match="Extra inputs"):
        asyncio.run(mcp.call_tool("search", {"query": "x", "allow_query_cloud": True}))


@pytest.mark.parametrize("position", [{"page": 8}, {"line_start": 10, "line_end": 30}])
def test_source_ref_roundtrip_and_override(position):
    ref = make_source_ref(**IDS, location=position)
    assert parse_source_ref(ref) == IDS | position
    override = {"page": 9} if "page" in position else {"line_start": 11, "line_end": 12}
    args = parse_source_ref(ref, override)
    assert args == IDS | override
    assert parse_source_ref(make_source_ref(**IDS, location=override)) == args


@pytest.mark.parametrize("suffix", ["?page=0", "?page=true", "?page=1&page=2", "?page=1&x=2",
    "?page=1&line_start=1&line_end=2", "?line_start=3&line_end=2", "?page=1#fragment"])
def test_source_ref_rejects_invalid_query(suffix):
    base = make_source_ref(**IDS, location={"page": 1}).split("?")[0]
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "INVALID_SOURCE_REF"):
        parse_source_ref(base + suffix)


@pytest.mark.parametrize("location", [{}, {"page": True}, {"page": -1}, {"line_start": 1},
    {"page": 1, "line_start": 1, "line_end": 2}, {"line_start": 2, "line_end": 1}])
def test_source_ref_rejects_invalid_override(location):
    with pytest.raises(KnowledgeError):
        parse_source_ref(make_source_ref(**IDS, location={"page": 1}), location)


def test_source_ref_requires_position_and_exact_identity_uri():
    base = make_source_ref(**IDS, location={"page": 1}).split("?")[0]
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "READ_LOCATION_REQUIRED"):
        parse_source_ref(base)
    assert parse_source_ref(base, {"page": 2}) == IDS | {"page": 2}
    for bad in (base.replace("noodlekb:", "https:"), base.replace("sources/", "user@sources/"),
                base.replace(IDS["file_id"], "../wrong")):
        with pytest.raises(KnowledgeError):
            parse_source_ref(bad + "?page=1")


def test_client_profiles_default_local_are_immutable_and_never_choose_cloud_implicitly():
    app = SimpleNamespace(state=SimpleNamespace(mcp_profiles=parse_profiles({"codex": {
        "allowed_presets": ["local_bm25", "fast"], "default_preset": "fast"}})))
    assert select_preset(profile_for(app, Actor("codex")), None) == "fast"
    for actor in (OWNER, Actor("other")):
        profile = profile_for(app, actor)
        assert select_preset(profile, None) == "local_bm25"
        with pytest.raises(KnowledgeError, check=lambda e: e.code == "MCP_PRESET_NOT_ALLOWED"):
            select_preset(profile, "fast")
    with pytest.raises(TypeError):
        app.state.mcp_profiles["other"] = profile


@pytest.mark.parametrize("raw", ['{"x":{},"x":{}}', '[]', {"x": {"allowed_presets": ["fast"], "default_preset": "enhanced"}},
    {"x": {"allowed_presets": ["fast", "fast"], "default_preset": "fast"}},
    {"x": {"allowed_presets": ["fast"], "default_preset": "fast", "allow_cloud": True}}])
def test_invalid_client_profiles_fail_before_startup(raw):
    with pytest.raises(ValueError):
        parse_profiles(raw)


@pytest.mark.parametrize("character", [" ", "\t", "\r", "\n", "\x00", "\x7f"])
def test_source_ref_rejects_urlparser_whitespace_normalization(character):
    ref = make_source_ref(**IDS, location={"page": 1})
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "INVALID_SOURCE_REF"):
        parse_source_ref(ref.replace("noodlekb", "noodle" + character + "kb"))


def test_settings_replace_revalidates_existing_frozen_client_profiles(tmp_path):
    root = tmp_path / "knowledge"
    root.mkdir()
    settings = Settings("postgresql+psycopg://test:test@localhost/test", root, tmp_path / "data", "x" * 32,
        mcp_client_profiles={"codex": {"allowed_presets": ["fast"], "default_preset": "fast"}})
    changed = replace(settings, answer_timeout_seconds=44)
    assert changed.mcp_client_profiles == settings.mcp_client_profiles
    with pytest.raises(TypeError):
        changed.mcp_client_profiles["other"] = changed.mcp_client_profiles["codex"]


def test_evidence_permission_is_explicit_bool_and_survives_profile_reparse():
    raw = {"reader": {"allowed_presets": ["fast"], "default_preset": "fast", "allow_evidence_cloud": True}}
    parsed = parse_profiles(raw)
    assert parsed["reader"].allow_evidence_cloud is True
    assert parse_profiles(parsed) == parsed
    assert parse_profiles({"reader": {"allowed_presets": ["fast"], "default_preset": "fast"}})["reader"].allow_evidence_cloud is False
    for bad in (1, "true", None):
        raw["reader"]["allow_evidence_cloud"] = bad
        with pytest.raises(ValueError):
            parse_profiles(raw)
