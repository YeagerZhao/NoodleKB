"""Optional, open-vocabulary concept proposals beside a frozen writing plan."""
from hashlib import sha256
import logging
import re
from typing import Annotated, Literal

from pydantic import Field, ValidationError

from .generation_contracts import Contract, canonical_hash
from .generation_planning import Id


TOPIC_POLICY = "plan-topics-v1"
TOPIC_RULES = (
    " Also return topic_candidates for cross-document reading, or [] if none. "
    "Propose the central concepts and substantial chapter subjects in this source, in any field. "
    "Give concise Chinese names, precise one-sentence definitions and genuine equivalent English "
    "names or abbreviations in aliases. Use [] when unsure. Use a name the note will actually explain. "
    "Never list a variable, application, component, variant or parent subject as an alias. "
    "Exclude passing mentions, comparison baselines, references and generic labels. "
    "Use exact goal_ids from the goals that explain each concept. Prioritize the main task if space is short."
)
_Name = Annotated[str, Field(min_length=1, max_length=100)]


class _Proposal(Contract):
    name: _Name
    aliases: list[_Name] = Field(default_factory=list, max_length=6)
    definition: str = Field(min_length=1, max_length=260)
    role: Literal["main", "core_section"]
    goal_ids: list[Id] = Field(min_length=1, max_length=12)


def topic_schema(schema):
    # Keep the writing and publication contracts unchanged. This field is
    # optional and each malformed suggestion is discarded independently.
    field = {"type": "array", "items": _Proposal.model_json_schema(), "maxItems": 12}
    return schema | {"properties": schema["properties"] | {"topic_candidates": field}}


def split_topics(payload):
    """Strip the optional field before strict plan/review validation."""
    if not isinstance(payload, dict) or "topic_candidates" not in payload:
        return payload, None
    core = dict(payload)
    raw = core.pop("topic_candidates")
    if not isinstance(raw, list):
        return core, None
    proposals = []
    for item in raw[:12]:
        try:
            topic = _Proposal.model_validate(item)
        except ValidationError:
            continue
        if all(s.strip() and s.isprintable() and "noodlekb:" not in s.casefold()
               for s in [topic.name, topic.definition, *topic.aliases]):
            proposals.append(topic.model_dump())
    return core, proposals if proposals or not raw else None


_INCIDENTAL = re.compile(
    r"^(?:#|>|!\[|\||参考文献|参考资料|另见|参见|待补|\[\d+\])|仅作(?:为)?对比|仅提及|"
    r"^(?:\*\*[^*\n]+\*\*|__[^_\n]+__)$|"
    r"不(?:讨论|涉及|展开)|作为基线|for comparison only|as a baseline|"
    r"基线(?:是|为|模型为|\s+[A-Za-z])|\bbaseline\s+(?:is|was|of)\b|"
    r"^[-*]\s*[“\"‘'][^”\"’']{1,40}[”\"’']\s*(?:指|表示|denotes?\b)", re.I)


def _anchor(pattern, markdown, heading, final_text):
    # A mention in a long list, caption or table is not evidence of a main topic.
    lines = []
    for raw in markdown.splitlines():
        line = raw.strip()
        if len(line) < 20 or line.count("|") >= 2 or _INCIDENTAL.search(line):
            continue
        match = pattern.search(line)
        if match:
            lines.append((line, match.start()))
    # A bilingual introduction is one mention, even if both labels match.
    mentions = (pattern.search(s) for line, _ in lines for s in re.split(r"[。！？]|[.!?]\s", line))
    if not lines or not (pattern.search(heading) or sum(bool(m) for m in mentions) >= 2):
        return None
    for line, index in lines:
        start = min(max(0, index - 15), max(0, len(line) - 60))
        anchor = line[start:start + 60]
        if anchor in final_text:
            return anchor
    return None


def _phrase(term):
    # Allow English typography and plural head nouns, not substring matches in abbreviations.
    if re.fullmatch(r"[a-zA-Z]+(?:[- ‐‑–][a-zA-Z]+)+", term):
        words = re.split(r"[- ‐‑–]", term)
        last = words[-1].lower()
        if len(last) > 3 and not last.endswith(("ss", "is", "us")):
            words[-1] = last.removesuffix("s") + "s?"
        return r"[- ‐‑–]+".join(words)
    # Chinese prose often spaces a Latin name differently from a heading.
    # Match that boundary only, preserving the exact source text for anchors.
    parts = re.split(r"(?<=[\u3400-\u9fff])[ \t]*(?=[A-Za-z0-9])|"
                     r"(?<=[A-Za-z0-9])[ \t]*(?=[\u3400-\u9fff])", term)
    return r"[ \t]*".join(map(re.escape, parts))


def _labels(topic, text, headings):
    """A model suggestion is not proof that two names are interchangeable."""
    name = topic["name"].strip()
    stem = re.sub(r"(?:机制|架构| mechanism| architecture)$", "", name, flags=re.I).strip()
    if len(stem) < 2:
        stem = name
    primary = _phrase(stem)

    def pattern(label):
        return re.compile(r"(?<![a-z0-9_])(?:" + label + r")(?![a-z0-9_])", re.I)

    # Normalize emphasis only for inspecting bilingual introductions. Evidence
    # anchors still have to occur verbatim in the published Markdown.
    introductions = re.sub(r"\*\*([^*\n]+)\*\*", r"\1", text)
    aliases = []
    for item in topic["aliases"]:
        alias = item.strip()
        if len(alias) < 2 or alias.casefold() == name.casefold() or alias in aliases:
            continue
        # Keep only the same label or a translation introduced in the note.
        # An unrelated term elsewhere in the same section is not an alias.
        other = _phrase(alias)
        intro = re.search(rf"(?<![a-z0-9_])(?:{primary}[ \t]*[（(]{other}|{other}[ \t]*[（(]{primary})"
                          r"(?:[,，][ \t]*([a-z]{2,8}))?[）)]", introductions, re.I)
        if alias.casefold() == stem.casefold() or intro:
            aliases.append(alias)
        if intro and (short := intro[1]) and short in topic["aliases"] and short not in aliases:
            initials = "".join(word[0] for word in re.findall(r"[a-zA-Z]+", alias))
            if short.isupper() and short == initials.upper():
                aliases.append(short)

    if not aliases and not pattern(primary).search(text):
        # A translated proposal may describe a note written in another language.
        # Require one unambiguous label used in both the plan and the body.
        matching = {a.strip() for a in topic["aliases"] if len(a.strip()) >= 2
                    and a.strip().casefold() not in name.casefold()
                    and pattern(_phrase(a.strip())).search(headings)
                    and pattern(_phrase(a.strip())).search(text)}
        if len(matching) == 1:
            aliases = list(matching)
    topic["aliases"] = aliases
    return pattern("|".join([primary, *map(_phrase, aliases)]))


def _supported(proposals, plan, atoms, rendered, repair):
    sections = {s["goal"]["goal_id"]: s for s in plan["sections"] if s.get("goal")}
    adopted = {a["atom_key"]: set(a["evidence_ids"]) for a in rendered["manifest"]["atoms"]}
    pending = set(((rendered["manifest"].get("delivery") or {}).get("advisory") or {}).get("atom_keys", ()))
    by_key = {a["atom_key"]: a for a in atoms}
    repaired = {(r["atom_key"], r["block_key"]): r["result_sha256"]
                for r in (repair or {}).get("ledger", ()) if r["status"] == "adopted"}
    for proposal in proposals:
        topic = dict(proposal)
        ids = set(topic.pop("goal_ids"))
        if not ids or not ids <= sections.keys():
            continue
        blocks = []
        for goal_id, section in sections.items():
            if goal_id not in ids:
                continue
            heading = " ".join([section["title"], section["question"], *section["goal"]["must_cover"]])
            for task in section["tasks"]:
                key = task["atom_key"]
                if key in pending:
                    continue
                for block in by_key.get(key, {}).get("blocks", ()):
                    ref = block["block_key"]
                    if "fallback_block:" + ref in by_key[key].get("gaps", ()):
                        continue
                    evidence = block["evidence_ids"]
                    if not evidence or not set(evidence) <= adopted.get(key, set()):
                        continue
                    if (key, ref) in repaired and canonical_hash(block) != repaired[key, ref]:
                        continue
                    body = block["markdown"]
                    blocks.append((key, ref, evidence, body, heading))
        text = "\n".join(line for _, _, _, body, _ in blocks for line in body.splitlines()
                         if line.strip() and line in rendered["markdown"] and not _INCIDENTAL.search(line.strip()))
        pattern = _labels(topic, text, "\n".join(b[-1] for b in blocks))
        supports = []
        for key, ref, evidence, body, heading in blocks:
            anchor = _anchor(pattern, body, heading, rendered["markdown"])
            if anchor:
                supports.append({"atom_key": key, "block_key": ref, "evidence_ids": evidence,
                                 "anchor": anchor, "markdown_sha256": sha256(body.encode()).hexdigest()})
        if supports:
            yield topic | {"supports": supports}


def topic_progress(proposals, plan, atoms, rendered, repair=None):
    """Only a published revision may later consume this private job metadata."""
    if proposals is None:
        return {}
    try:
        return {"topic_candidates": list(_supported(proposals, plan, atoms, rendered, repair))}
    except Exception as error:
        # Optional annotation must not prevent the checked note from being saved.
        logging.getLogger(__name__).warning("Topic evidence unavailable (%s)", type(error).__name__)
        return {}


def replay_topic_progress(progress, atoms, markdown):
    """Recheck an exact published v4 snapshot from its adopted AtomResult bodies."""
    candidate = progress.get("candidate") or {}
    if sha256(markdown.encode()).hexdigest() != candidate.get("sha256"):
        return {}
    manifest = candidate.get("manifest") or {}
    if not manifest.get("atoms") or not progress.get("plan"):
        return {}
    expected = {a["atom_key"]: a["result_sha256"] for a in manifest["atoms"]}
    if len(atoms) != len(expected) or {a["atom_key"]: canonical_hash(a) for a in atoms} != expected:
        return {}
    raw = progress.get("topic_proposals", (progress.get("advisory_review") or {}).get("topic_proposals"))
    _, proposals = split_topics({"topic_candidates": raw})
    return topic_progress(proposals, progress["plan"], atoms, {"manifest": manifest, "markdown": markdown},
                          progress.get("v4_repair"))
