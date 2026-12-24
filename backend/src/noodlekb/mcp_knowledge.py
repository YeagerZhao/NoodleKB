"""The single MCP adapter; exact source reading remains an internal service."""
from .mcp_policy import profile_for, select_preset
from .rag_search import search_knowledge


def search_evidence(app, actor, query, prefix=None, preset=None, *, policy=None):
    profile = profile_for(app, actor, policy)
    selected = select_preset(profile, preset)
    result, _ = search_knowledge(app.state.service, query, prefix, preset=selected, actor=actor,
                               allow_evidence_cloud=profile.allow_evidence_cloud)
    return result
