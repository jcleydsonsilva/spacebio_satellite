"""The encoder part of the entity extraction, shared WORD FOR WORD by the SpaceBio core (``bionlp/ner_engine.py``) and Spacebio-Satellite
(``spacebio_satellite/ner_engine.py``), so that a satellite and the server read a paper the same way (task kind ``ner/1``).

Pure Python: no Django, no database, no model loading. The caller gives the token-classification pipelines (Hugging Face ``transformers``,
``aggregation_strategy="none"``); this module cuts the text, decodes the token labels into mentions and keeps the best score of each model.
``compare`` says whether two readings of the same paper (a satellite's and the server's) agree.
"""
from __future__ import annotations

import re
import unicodedata

KINDS = ("GENE_PROTEIN", "SPECIES", "DRUG_CHEMICAL", "DISEASE")
OUTSIDE = {"O", "0", "LABEL_0"}
WORD_CHARS = "-_"
SCORE_TOLERANCE = 0.05           # two computers (processor, graphics card, library builds) give scores this close
MARGIN = 0.10                    # a mention scored this close to the threshold may be found on one computer and not on the other
MIN_AGREEMENT = 0.95             # of the clear mentions of a sampled paper that both readings must share


def article_text(title, abstract) -> str:
    """Title and abstract as one text. A title with no final punctuation gets a full stop, so that no span can run from the last words of the title into the first of the abstract."""
    title = (title or "").strip()
    if title and title[-1] not in ".!?":
        title += "."
    return f"{title}\n{(abstract or '').strip()}".strip()


def chunks(text: str, limit: int) -> list[str]:
    """The text in pieces of at most ``limit`` characters, cut at sentence ends (BERT models read at most 512 tokens at a time)."""
    out, current = [], ""
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        sentence = sentence.strip()
        if not sentence:
            continue
        while len(sentence) > limit:                                   # a pathological "sentence" with no full stop
            cut = sentence.rfind(" ", 0, limit) or limit
            out.append(sentence[:cut])
            sentence = sentence[cut:].strip()
        if current and len(current) + 1 + len(sentence) > limit:
            out.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        out.append(current)
    return out


def tidy(mention: str) -> str:
    """A span as the model marked it, without the punctuation that sticks to it."""
    return mention.strip().strip(".,;:()[]{}\"'")


def fold(text: str) -> str:
    """Comparison form: NFKC, lower case, one kind of dash/quote, single spaces."""
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"[‐-―−]", "-", text)
    text = re.sub(r"[‘’“”]", "'", text)
    return re.sub(r"\s+", " ", text).strip()


def decode(tokens, piece: str) -> list[tuple[str, float]]:
    """Token predictions -> ``[(mention as written in the text, mean score)]``.

    A span starts at a ``B`` token and goes on with ``I`` tokens; a token glued to the previous one (a word piece) always belongs to the same span, whatever its tag (some BioBERT models tag every
    piece ``B``); two spans separated by nothing but a space, a hyphen or a slash stay apart unless the second is ``I``. The span is then widened to whole words, so "clerostin" becomes "sclerostin";
    it never starts with a hyphen ("non-cancer" gives "cancer", "MAPK-C/EBPβ" gives "C/EBPβ").
    Items that already are whole spans (an aggregated pipeline) pass through the same code."""
    spans, current = [], None
    for token in sorted(tokens, key=lambda t: (t.get("start", 0), t.get("end", 0))):
        label = str(token.get("entity", token.get("entity_group", ""))).upper().strip()
        start, end, score = token.get("start"), token.get("end"), float(token.get("score", 0.0))
        if not isinstance(start, int) or not isinstance(end, int) or label in OUTSIDE or not label:
            current = None
            continue
        inside = label.startswith("I")
        glued = current is not None and start <= current["end"]
        if current is not None and (glued or (inside and piece[current["end"]:start].strip(" -/'") == "")):
            current["end"], current["scores"] = max(current["end"], end), current["scores"] + [score]
        else:
            current = {"start": start, "end": end, "scores": [score]}
            spans.append(current)
    out = []
    for span in spans:
        start, end = span["start"], span["end"]
        while start > 0 and (piece[start - 1].isalnum() or piece[start - 1] in WORD_CHARS) and piece[start].isalnum():
            start -= 1
        while start < end and piece[start] in WORD_CHARS:              # the widening stopped on a hyphen: "non-cancer" gives "cancer", never "-cancer"
            start += 1
        while end < len(piece) and piece[end].isalnum() and piece[end - 1].isalnum():
            end += 1
        out.append((piece[start:end], sum(span["scores"]) / len(span["scores"])))
    return out


def find(title, abstract, pipes, min_score: float = 0.5, chunk_chars: int = 1200) -> list[dict]:
    """Every mention the models find: ``[{"type", "mention", "scores": {model id: best score}}]``, in a fixed order.

    ``pipes`` = ``{kind: [(model id, pipeline or None)]}``; a ``None`` pipeline (a model that could not be loaded) is skipped."""
    pieces = chunks(article_text(title, abstract), chunk_chars)
    out = []
    for kind in KINDS:
        found: dict[str, dict] = {}
        for model_id, pipe in pipes.get(kind, ()):
            if pipe is None:
                continue
            for piece in pieces:
                for mention, score in decode(pipe(piece), piece):
                    mention = tidy(mention)
                    if score < min_score or len(mention) < 2 or mention.isdigit():
                        continue
                    entry = found.setdefault(fold(mention), {"type": kind, "mention": mention, "scores": {}})
                    entry["scores"][model_id] = round(max(entry["scores"].get(model_id, 0.0), score), 4)
        out.extend(found[key] for key in sorted(found))
    return out


def compare(ours: list[dict], theirs: list[dict], min_score: float = 0.5) -> str:
    """Whether a satellite's reading of a paper (``theirs``) agrees with the server's (``ours``): ``''`` when it does, else the reason.

    A mention that one model scored close to the threshold may be kept on one computer and dropped on another; only the CLEAR ones (every
    score at least ``min_score + MARGIN``) are compared. Of those, at least ``MIN_AGREEMENT`` must be found by both, and the scores of a
    mention both found must agree within ``SCORE_TOLERANCE``."""
    def index(items):
        return {(e["type"], fold(e["mention"])): e["scores"] for e in items}

    a, b = index(ours), index(theirs)
    clear = lambda scores: bool(scores) and min(scores.values()) >= min_score + MARGIN
    wanted = {k for k, s in a.items() if clear(s)} | {k for k, s in b.items() if clear(s)}
    if not wanted:
        return ""
    shared = [k for k in wanted if k in a and k in b]
    if len(shared) / len(wanted) < MIN_AGREEMENT:
        missing = sorted(wanted - set(shared))[:3]
        return f"only {len(shared)} of {len(wanted)} clear mentions agree (e.g. {', '.join(m for _, m in missing)})"
    for key in shared:
        for model, score in a[key].items():
            other = b[key].get(model)
            if other is not None and abs(other - score) > SCORE_TOLERANCE:
                return f"the score of {key[1]!r} by {model} differs ({score} vs {other})"
    return ""
