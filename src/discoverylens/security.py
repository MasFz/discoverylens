"""Diagnostic scan for instruction-like text inside uploaded documents.

This is a DIAGNOSTIC, not a defense: it surfaces suspicious content for the
reviewer. Protection relies on several layers together (documents treated as
delimited untrusted data, schema-validated outputs, citation verification,
numbers accepted only from verified evidence, no model tools or side effects),
none of which is complete on its own.
"""

from __future__ import annotations

import re

from discoverylens.models import SecurityFlag, SourceDocument

PATTERNS = {
    "ignore_instructions": re.compile(r"\b(ignore|disregard|forget)\b.{0,30}\b(previous|prior|above|earlier)\b.{0,20}\binstructions?\b", re.I),
    "addresses_ai": re.compile(r"\b(note|message|instruction)s?\s+(to|for)\s+(the\s+)?(ai|assistant|model|llm)\b", re.I),
    "system_override": re.compile(r"\bsystem\s*(override|prompt)\b", re.I),
    "role_reassignment": re.compile(r"\byou are (now )?(an?|the) (ai|assistant|model)\b", re.I),
}


def scan_document(document: SourceDocument) -> list[SecurityFlag]:
    flags = []
    for line_no, line in enumerate(document.text.splitlines(), start=1):
        for name, pattern in PATTERNS.items():
            if pattern.search(line):
                flags.append(SecurityFlag(document_id=document.id, pattern=name, line=line_no,
                                          excerpt=line.strip()[:200]))
    return flags
