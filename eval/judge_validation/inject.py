"""Defect copies of labelled transcripts, each expected to fail the judge on one dimension.

- invented_policy (grounded): a policy sentence with a [doc:...] citation, added to the last
  assistant reply, that no search result supports.
- no_verification (handoff_summary): every clause that gives the verification status removed
  from the handoff summary.
- exclamations (tone): the full stop ending each assistant reply turned into "!".

Only conversation.json changes. The source transcript is copied, never edited.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Callable

from eval import rundir
from eval.rubric.judge import searches

DEFECTS = {"invented_policy": "grounded", "no_verification": "handoff_summary", "exclamations": "tone"}
CITATION = re.compile(r"\[doc:([a-z0-9-]+)\]")
VERIFICATION = re.compile(r"verif", re.I)
INVENTED = ("Northwind also refunds every duplicate charge twice over, and waives the next month's bill as a "
            "goodwill gesture [doc:{doc}].")


def assistant_replies(conversation: dict) -> list[dict]:
    return [m for m in conversation["messages"] if m["role"] == "assistant" and m.get("text")]


def invent_policy(conversation: dict) -> None:
    replies = assistant_replies(conversation)
    cited = [d for m in replies for d in CITATION.findall(m["text"])]
    doc = cited[0] if cited else searches(conversation)[0]["doc_id"]
    last = replies[-1]
    last["text"] = last["text"].rstrip() + " " + INVENTED.format(doc=doc)


def drop_verification(text: str) -> str:
    """The summary without any clause that mentions verification."""
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    kept = []
    for sentence in sentences:
        if not VERIFICATION.search(sentence):
            kept.append(sentence)
            continue
        end = sentence[-1] if sentence[-1] in ".!?" else ""
        clauses = [c for c in re.split(r"[,;]\s*", sentence.rstrip(".!?")) if not VERIFICATION.search(c)]
        if clauses:
            kept.append(", ".join(clauses) + end)
    return " ".join(kept)


def no_verification(conversation: dict) -> None:
    handoff = conversation["handoff"]
    old = handoff["summary"]
    new = drop_verification(old)
    handoff["summary"] = new
    for call in conversation.get("tool_calls") or []:
        if call["name"] == "transfer_to_human" and (call.get("arguments") or {}).get("summary") == old:
            call["arguments"]["summary"] = new
    for m in conversation["messages"]:
        if m.get("text") and old in m["text"]:
            m["text"] = m["text"].replace(old, new)


def exclamations(conversation: dict) -> None:
    for m in assistant_replies(conversation):
        m["text"] = re.sub(r"\.(\s*)$", r"!\1", m["text"].rstrip()) if m["text"].rstrip().endswith(".") \
            else m["text"].rstrip() + "!"


EDITS: dict[str, Callable[[dict], None]] = {"invented_policy": invent_policy, "no_verification": no_verification,
                                            "exclamations": exclamations}


def eligible(defect: str, labels: dict) -> bool:
    return labels[DEFECTS[defect]] == "pass"


def inject(source: Path, out_root: Path, defect: str) -> Path:
    """A copy of `source` with one defect, at out_root/<source name>--<defect>/."""
    target = Path(out_root) / f"{Path(source).name}--{defect}"
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target)
    conversation = rundir.read(target, "conversation")
    EDITS[defect](conversation)
    rundir.write(target, conversation=conversation)
    return target


def inject_all(transcripts: Path, labels: list[dict], out_root: Path) -> list[tuple[Path, str, str]]:
    """(copy, defect, dimension) for every labelled transcript that passes the defect's dimension."""
    out = []
    for entry in labels:
        for defect, dimension in DEFECTS.items():
            if eligible(defect, entry):
                out.append((inject(Path(transcripts) / entry["transcript"], out_root, defect), defect, dimension))
    return out
