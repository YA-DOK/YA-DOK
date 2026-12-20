"""Text normalization shared by indexing and querying.

British/American spelling is folded (paediatric/pediatric, diarrhoea/diarrhea)
because the source books mix both, and OCR noise is filtered conservatively.
"""
from __future__ import annotations

import re
import unicodedata

_TOKEN = re.compile(r"[a-z0-9]+")

STOPWORDS = frozenset(
    ["a", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by", "can", "could", "did", "do", "does", "for", "from", "had", "has", "have", "if", "in", "into", "is", "it", "its", "may", "might", "more", "most", "no", "not", "of", "on", "or", "our", "should", "so", "some", "such", "than", "that", "the", "their", "them", "then", "there", "these", "they", "this", "those", "to", "was", "were", "what", "when", "where", "which", "while", "who", "will", "with", "would", "you", "your", "he", "she", "his", "her", "him", "we", "us", "i", "also", "any", "each", "other", "only", "same", "very", "just", "about", "after", "before", "over", "under", "up", "out", "per", "via", "etc", "eg", "ie", "mention", "cases", "case", "child", "children", "patient", "patients"]
)

# Spellings are folded to a single form on both sides of the index.
_FOLDS = (("ae", "e"), ("oe", "e"))
_ALIASES = {
    "xray": "xray", "xrays": "xray", "radiograph": "xray", "radiography": "xray",
    "cxr": "xray", "radiographs": "xray",
    "dyspnoea": "dyspnea",
}


def _stem(token: str) -> str:
    if len(token) <= 3:
        return token
    if token.endswith("ies") and len(token) > 4:
        return token[:-3] + "y"
    if token.endswith("sses"):
        return token[:-2]
    if token.endswith("ing") and len(token) > 5:
        return token[:-3]
    if token.endswith("es") and len(token) > 4 and token[-3] in "sxz":
        return token[:-2]
    if token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    return token


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower().replace("x-ray", "xray").replace("x ray", "xray")
    return text


def tokenize(text: str, *, keep_stopwords: bool = False) -> list[str]:
    tokens: list[str] = []
    for raw in _TOKEN.findall(normalize_text(text)):
        for old, new in _FOLDS:
            raw = raw.replace(old, new)
        raw = _ALIASES.get(raw, raw)
        if len(raw) < 2 and not raw.isdigit():
            continue
        if not keep_stopwords and raw in STOPWORDS:
            continue
        tokens.append(_stem(raw))
    return tokens


def alnum_ratio(line: str) -> float:
    stripped = line.strip()
    if not stripped:
        return 0.0
    return sum(ch.isalnum() or ch.isspace() for ch in stripped) / len(stripped)
