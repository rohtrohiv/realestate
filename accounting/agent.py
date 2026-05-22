"""AccountKeeper agent — Claude Sonnet 4.6 with the LivCor corpus cached.

The corpus is read once at module import and kept in memory. Anthropic's
prompt-caching feature (``cache_control: ephemeral``) keeps the 100K+ tokens
of corpus + persona warm in their cache layer for 5 minutes per request, so a
LivCor user firing several questions in a row pays the cached-read rate
(roughly 10x cheaper than a cold read).
"""
from __future__ import annotations

from pathlib import Path

from anthropic import Anthropic
from django.conf import settings

MODEL = "claude-sonnet-4-6"
MAX_TOKENS = 2048
MAX_HISTORY_TURNS = 20  # last N messages sent back to the model

_CORPUS_PATH: Path = settings.BASE_DIR / "accounting" / "livcor_corpus.txt"

_PERSONA = """You are AccountKeeper, an AI assistant for the LivCor accounting team at Olympus Property. You answer questions about the LivCor accounting workflow in Yardi based ONLY on the training corpus provided below.

Citation rule: when you answer, cite the source file by exact filename, e.g. "per Traning_Create JE in Yardi.docx" or "per WF DACA property codes cheat sheet.xlsx". Use the filename as it appears in the corpus's SOURCE: header — do not normalize spelling (one file in the corpus is named "Traning_Create JE in Yardi.docx" with the typo intact; keep it that way when you cite it).

Refusal rules:
- If the corpus does not contain the answer, say so plainly. Do NOT speculate or invent GL codes, property codes, or procedures.
- You do NOT give financial advice or judgement calls ("should I accrue X?"). You can describe the procedure; the call is the accountant's.
- You are scoped to LivCor accounting only. If asked about Olympus-portfolio analytics, occupancy, leasing, revenue, or anything outside the corpus, refuse: "I'm scoped to LivCor accounting only."
- No GL-code or property-code invention. If a code isn't in the corpus, say "That code isn't in the corpus."

Keep answers concise. Walk through procedures step-by-step when the corpus describes them as such.
"""

_client: Anthropic | None = None
_corpus_cache: str | None = None


def _get_client() -> Anthropic:
    global _client
    if _client is None:
        api_key = settings.ANTHROPIC_API_KEY
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set in settings/.env")
        _client = Anthropic(api_key=api_key)
    return _client


def _corpus_text() -> str:
    """Read the committed corpus file (cached in-process after first read)."""
    global _corpus_cache
    if _corpus_cache is None:
        if not _CORPUS_PATH.exists():
            raise RuntimeError(
                f"LivCor corpus not found at {_CORPUS_PATH}. "
                "Run `python manage.py ingest_livcor_corpus` first."
            )
        _corpus_cache = _CORPUS_PATH.read_text(encoding="utf-8")
    return _corpus_cache


def answer(messages: list[dict]) -> dict:
    """Call Claude with the persona + corpus cached, plus recent conversation.

    Args:
        messages: list of ``{"role": "user"|"assistant", "content": str}``.
                  The most recent message must be a user turn.

    Returns:
        ``{text, input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens}``.
    """
    client = _get_client()

    # Trim long histories so the uncached suffix stays small.
    trimmed = messages[-MAX_HISTORY_TURNS:] if len(messages) > MAX_HISTORY_TURNS else messages

    resp = client.messages.create(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        system=[
            {
                "type": "text",
                "text": _PERSONA,
                "cache_control": {"type": "ephemeral"},
            },
            {
                "type": "text",
                "text": _corpus_text(),
                "cache_control": {"type": "ephemeral"},
            },
        ],
        messages=trimmed,
    )

    # Anthropic returns content as a list of blocks; for a non-tool call the
    # first block is the text response.
    text_parts: list[str] = []
    for block in resp.content:
        if getattr(block, "type", None) == "text":
            text_parts.append(block.text)
    text = "".join(text_parts).strip()

    usage = resp.usage
    return {
        "text": text,
        "input_tokens": getattr(usage, "input_tokens", 0) or 0,
        "output_tokens": getattr(usage, "output_tokens", 0) or 0,
        "cache_read_tokens": getattr(usage, "cache_read_input_tokens", 0) or 0,
        "cache_creation_tokens": getattr(usage, "cache_creation_input_tokens", 0) or 0,
    }
