"""Match a proposed subject against confirmed names in one visible project."""
import re
import unicodedata


_HAN = r"[\u3400-\u9fff]"
_WORDS = re.compile(r"[a-z0-9]+|" + _HAN + "+")
_COMMON = set("the and for with that are this from into using uses model method "
              "一种 通过 用于 基于 进行 实现 不同 方法 可以 模型 利用".split())


def normalize_name(s: str) -> str:
    """Preserve meaningful symbols (C++, C#, versions) and word boundaries."""
    text = unicodedata.normalize("NFKC", s).casefold()
    text = re.sub(r"(?<=[a-z])[-‐‑–](?=[a-z])", " ", text)
    text = re.sub(r"(?<=" + _HAN + r")\s+|\s+(?=" + _HAN + ")", "", text)
    return " ".join(text.split())


def _label(name):
    name = normalize_name(name)
    # A plural English head noun at the end of a phrase, not an acronym.
    if re.search(r" [a-z]{4,}s$", name) and not name.endswith(("ss", "is", "us")):
        return name[:-1]
    if re.search(r" [a-z]{4,}\(s\)$", name):
        return name[:-3]
    return name


def _terms(text):
    terms = set()
    for token in _WORDS.findall(normalize_name(text)):
        if token.isascii():
            if len(token) > 2:
                terms.add(token)
        else:
            terms.update(token[i:i + 2] for i in range(len(token) - 1))
    return terms - _COMMON


def _profile(item):
    primary = _label(item["name"])
    names = {primary, *map(_label, item.get("aliases", ()))}
    names.discard("")
    initials = {"".join(word[0] for word in name.split()) for name in names
                if re.fullmatch(r"[a-z]+(?: [a-z]+){2,7}", name)}
    # Repeating the label in both definitions is not independent context.
    context = _terms(item.get("definition", "")) - _terms(", ".join(names))
    return primary, names, initials, context


def _qualified(a, b):
    # A generic descriptor can vary across translations. A narrower modifier
    # is significant, including when a model proposed the parent as an alias.
    short, long = sorted((re.sub(r"(?:机制|架构|模型| mechanism| architecture| model)$", "", s)
                          for s in (a, b)), key=len)
    if not short or short == long or short not in long:
        return False
    if short.isascii() and long.isascii() and " " in short:
        # A longer English inflection does not change the scope of a phrase.
        return f" {short} " in f" {long} "
    return True


def _compatible(proposal, known):
    name, names, initials, context = proposal
    title, confirmed, abbreviations, evidence = known
    common = {label for label in names & confirmed if len(label) > 1}
    direct = name in common
    expansion = name in abbreviations or title in initials
    if not (common or expansion):
        return False
    shared_phrase = any(" " in term for term in common)
    if name in initials & abbreviations and not shared_phrase:
        # Both sides spell out the same short form, with incompatible expansions.
        return False
    if name != title and (_qualified(name, title) or any(
            _qualified(term, label) for term in common for label in names ^ confirmed)):
        return False
    cross_language = bool(re.search(_HAN, name)) != bool(re.search(_HAN, title))
    if not (direct or expansion or shared_phrase or cross_language):
        return False

    shared = context & evidence
    if len(shared) >= 2 or any(len(word) >= 5 for word in shared):
        return True
    # A short form alone is ambiguous. A pair of names can bridge languages
    # when the two descriptions have no comparable vocabulary.
    if len(common) >= 2 and direct:
        scripts = {term.isascii() for term in context}
        if scripts.isdisjoint(term.isascii() for term in evidence):
            return True
    return direct and bool(shared) and len(common) >= 2


def match_concept(candidate: dict, existing: list[dict]) -> str | None:
    """Return a unique supported identity. Never merge by rank or by order."""
    proposal = _profile(candidate)
    if not proposal[0]:
        return None
    matches = {row["id"] for row in existing if _compatible(proposal, _profile(row))}
    return next(iter(matches)) if len(matches) == 1 else None


def rank_candidates(candidate: dict, existing: list[dict], limit: int = 4) -> list[str]:
    """Local shortlist for review only. Exact names precede lexical neighbours."""
    name, names, initials, context = _profile(candidate)
    if not name or limit <= 0:
        return []
    keywords = _terms(", ".join(names)) | context
    scores = {}
    for row in existing:
        title, confirmed, abbreviations, evidence = _profile(row)
        words = _terms(", ".join(confirmed)) | evidence
        same = bool(names & confirmed)
        expansion = name in abbreviations or title in initials
        similarity = len(words & keywords) / max(1, len(words | keywords))
        if same or expansion or similarity:
            scores[row["id"]] = (same, expansion, similarity)
    return sorted(sorted(scores), key=scores.get, reverse=True)[:limit]
