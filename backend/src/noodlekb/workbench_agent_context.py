"""Bounded, extractive conversation context. No model, durable summary or inferred grants."""
import re
from dataclasses import dataclass

from .workbench_chat_evidence import SOURCE_KEYS

HISTORY_WINDOW = 32
RECENT = 3
OLDER = 3


def _terms(text):
    text = text.casefold()
    return set(re.findall(r"[a-z0-9]+", text)) | set(re.findall(r"(?=([\u3400-\u9fff]{2}))", text))


def _clip(text, limit):
    if len(text) <= limit:
        return text
    # Preserve the qualification at the end of long questions and answers.
    return text[:limit * 2 // 3] + "…" + text[-(limit - limit * 2 // 3 - 1):]


@dataclass
class TurnContext:
    scope: tuple
    recent: list
    older: list
    anchors: dict
    previous: list
    scanned: int

    @classmethod
    def build(cls, scope, rows, question):
        recent, older, anchors, previous = [], [], {}, []
        terms = _terms(question)
        # Keep the beginning of the window and the two most relevant old exchanges.
        # Recency breaks ties. No fabricated summary or unbounded transcript.
        past = rows[:-RECENT]
        ranked = sorted(range(1, len(past)), key=lambda i: (
            len(terms & _terms(past[i]["question"] + " " + past[i]["answer"])), i), reverse=True)
        keep = {0, *ranked[:OLDER - 1]}
        for index, row in enumerate(rows):
            old = index < len(past)
            if old and index not in keep:
                continue
            entry = {"question": _clip(row["question"], 120 if old else 240),
                     "answer": _clip(row["answer"], 140 if old else 320)}
            first, extra = {}, []
            for e in row.get("evidence") or ():
                ref = tuple(e.get(k) for k in SOURCE_KEYS)
                loc = e.get("locator", {})
                page, start, end = loc.get("page"), loc.get("line_start"), loc.get("line_end")
                if ref not in scope:
                    continue
                if type(page) is int and page > 0:
                    anchor = (ref, page, None)
                elif type(start) is int and type(end) is int and 0 < start <= end:
                    anchor = (ref, start, end)
                else:
                    continue
                # Reserve one position per cited source before filling with
                # additional pages. Preserve the original four-read limit.
                if ref not in first:
                    first[ref] = anchor
                elif anchor != first[ref] and anchor not in extra and len(extra) < 3:
                    extra.append(anchor)
                if len(first) >= 4:
                    break
            refs = [*first.values(), *extra][:4]
            if refs:
                # Opaque, turn-local numbers. No source IDs, paths or previous quotes in the menu.
                key = len(anchors) + 1
                anchors[key] = refs
                entry["anchor"] = key
                if row.get("immediate"):
                    previous = refs
            (older if old else recent).append(entry)
        return cls(scope, recent, older, anchors, previous, len(rows))

    def decision(self, runtime):
        context = dict(selected_count=len(self.scope), following=runtime.following,
                       directory_scope=runtime.browse, previous_plan=bool(runtime.previous),
                       history=self.recent, note_target=bool(runtime.edit_target))
        if self.older:
            context["older_excerpts"] = self.older
        if runtime.organization:
            context["organization_result"] = runtime.organization.get("action")
        return context

    def answer_history(self, anchor=None):
        history = self.older + self.recent
        if anchor is None:
            return history
        # The chosen antecedent is retained longest under budget pressure.
        return [row for row in history if row.get("anchor") != anchor] + [
            dict(row, referenced=True) for row in history if row.get("anchor") == anchor]
