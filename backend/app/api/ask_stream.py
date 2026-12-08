import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
import json
import os
import re
import time

from groq import Groq
from dotenv import load_dotenv
from qdrant_client.models import FieldCondition, Filter, MatchAny, MatchValue

from app.core.limits import AI_GENERATION, UsageLimitError
from app.core.providers import (
    IncompleteGeneration,
    ProviderTimeout,
    classify_provider_error,
    groq_client_options,
    groq_stream_deadline_seconds,
    internal_error_payload,
)
from app.core.quota import charge as charge_quota
from app.core.usage_guard import precheck_ai_unit, rate_limit_ai_generation
from app.db.models import Paper
from app.db.session import session_scope
from app.rag.embedder import encode_query
from app.rag.vector_store import COLLECTION_NAME, client
from app.rag.reranker import rerank_results
from app.services.named_papers import indexed_papers, named_paper_ids
from app.services.retrieval_guard import keep_live_hits
from app.services.library_questions import (
    indexed_paper_titles,
    is_library_question,
    library_reply_parts,
)
from app.services.chat_store import (
    coerce_paper_id,
    load_chat_state,
    persist_assistant_turn,
    persist_user_turn,
)

load_dotenv()
# Explicit timeouts and a bounded retry count; see app/core/providers.py.
_groq_client = Groq(api_key=os.environ["GROQ_API_KEY"], **groq_client_options())
GROQ_MODEL = "openai/gpt-oss-120b"

#: Completion budget for one streamed answer. GROQ_MODEL is a reasoning
#: model, and its reasoning tokens are drawn from this same budget before
#: any answer text. At 512 it could spend the whole budget reasoning, and a
#: stream that stops on the budget is now an error rather than a truncated
#: answer, so the budget must leave room for both.
ASK_MAX_TOKENS = 2048

#: Groq's reasoning_effort for gpt-oss models. "low" keeps the reasoning
#: short, so more of ASK_MAX_TOKENS is left for the answer itself.
ASK_REASONING_EFFORT = "low"

router = APIRouter()

#: Never pass the question, the answer or an exception's message to this
#: logger: any of them can carry personal data, and a provider's exception
#: text can echo the request. Failure codes and type names only.
logger = logging.getLogger(__name__)

SEARCH_LIMIT = 8
TOP_CHUNKS = 4
#: Characters of evidence handed to the model. Chunks are up to 1500
#: characters, so at 4000 two long chunks could crowd out the other two of
#: the top TOP_CHUNKS. Raised from 4000 as measured in the eval variant
#: no-refs-ctx6000-rerank-off (backend/eval/results/compare-test.md).
MAX_CONTEXT = 6000
EVIDENCE_SEPARATOR = "\n\n"

# Matches the page locators the model is instructed to emit. Deliberately
# bracket-tolerant: models frequently substitute full-width CJK brackets
# (【 】) or parentheses for the ASCII form asked for in the prompt, and a
# strict r"\[Page (\d+)\]" would then match nothing and mark every piece of
# evidence uncited. A bracket of SOME kind is still required — matching a
# bare "Page 6" would false-positive on passage text the answer quotes.
CITED_PAGE_PATTERN = re.compile(r"[\[\(【]\s*Page\s*(\d+)\s*[\]\)】]", re.IGNORECASE)

#: Single words that mark a SHORT question as continuing the previous turn.
#: Matched as WHOLE TOKENS. The previous implementation tested
#: `word in question_lower`, a raw substring search over the entire
#: string, so "network" matched "work", "framework" matched "work" and
#: "architecture" matched "architecture" only by luck rather than by
#: intent. Any question containing such a substring was silently
#: rewritten with a stale topic prepended.
#:
#: These words only count in a short question (SHORT_QUESTION_TOKENS or
#: fewer): "what dataset does it use?" leans on the previous turn, but a
#: full question that happens to contain "use", "these" or "they" ("Which
#: datasets do these papers use to evaluate their methods?") brings its own
#: subject. Treating such questions as follow-ups locked them to the last
#: paper discussed, so a question about every paper was answered from one.
FOLLOW_UP_WORDS = frozenset(
    {
        "it", "they", "them", "this", "that", "these", "those",
        "its", "their", "algorithm", "hardware", "method", "methodology",
        "approach", "system", "work", "works", "used", "use",
        "implementation", "architecture", "dataset", "results",
        "accuracy", "performance", "advantages", "limitations",
        "why", "more",
    }
)

#: A question this short leans on the previous turn when it holds one of
#: FOLLOW_UP_WORDS. "and what are the limitations?" is 5 tokens.
SHORT_QUESTION_TOKENS = 7

#: Words that point back at the previous turn in a question of any length:
#: "Does it beat PatchCore on VisA in the reported experiments?"
BACK_REFERENCE_WORDS = frozenset({"it", "its"})

#: "this paper", "that method", "the same dataset": a determiner pointing
#: back, followed by the thing it points at.
BACK_REFERENCE_DETERMINERS = frozenset({"this", "that", "same"})
BACK_REFERENCE_NOUNS = frozenset(
    {
        "paper", "method", "approach", "model", "work", "study", "system",
        "framework", "dataset", "technique", "algorithm", "architecture",
        "one", "result", "results",
    }
)

#: Multi-word markers, matched as contiguous token sequences, in a question
#: of any length.
FOLLOW_UP_PHRASES = (
    ("future", "scope"),
    ("future", "work"),
    ("what", "about"),
    ("how", "about"),
    ("tell", "me", "more"),
    ("more", "about"),
    ("you", "mentioned"),
    ("previous", "answer"),
)

#: A question about several papers or the whole library is never a
#: follow-up, whatever else it contains: it must not be locked to the paper
#: of the previous turn. "papers" is plural on purpose; "this paper" still
#: points back.
LIBRARY_WIDE_WORDS = frozenset({"papers", "documents", "library"})
LIBRARY_WIDE_PHRASES = (
    ("each", "paper"),
    ("every", "paper"),
    ("all", "paper"),
)

#: Words, apostrophes and digits; everything else is a separator. This is
#: what makes "why?" match while "framework" does not.
_TOKEN_PATTERN = re.compile(r"[a-z0-9']+")


def tokenize_question(question: str) -> list:
    """Lowercase word tokens, punctuation discarded."""
    return _TOKEN_PATTERN.findall(question.lower())


def _has_phrase(tokens: list, phrase: tuple) -> bool:
    span = len(phrase)
    return any(
        tuple(tokens[start:start + span]) == phrase
        for start in range(len(tokens) - span + 1)
    )


def is_library_wide_question(question: str) -> bool:
    """Does the question ask about several papers or the whole library?"""
    tokens = tokenize_question(question)
    if LIBRARY_WIDE_WORDS.intersection(tokens):
        return True
    return any(_has_phrase(tokens, phrase) for phrase in LIBRARY_WIDE_PHRASES)


def is_follow_up_question(question: str) -> bool:
    """Does this question continue the previous turn?

    Whole-token matching only. A question about several papers or the
    whole library never is. Otherwise it is a follow-up when it:
      - holds "it"/"its", "this paper"-style back-references, or one of
        FOLLOW_UP_PHRASES, at any length; or
      - is short (SHORT_QUESTION_TOKENS or fewer) and holds one of
        FOLLOW_UP_WORDS.
    """
    tokens = tokenize_question(question)
    if not tokens:
        return False

    if is_library_wide_question(question):
        return False

    if BACK_REFERENCE_WORDS.intersection(tokens):
        return True

    for first, second in zip(tokens, tokens[1:]):
        if first in BACK_REFERENCE_DETERMINERS and second in BACK_REFERENCE_NOUNS:
            return True

    if any(_has_phrase(tokens, phrase) for phrase in FOLLOW_UP_PHRASES):
        return True

    return len(tokens) <= SHORT_QUESTION_TOKENS and bool(FOLLOW_UP_WORDS.intersection(tokens))

# The one configured refusal string. Defined once and interpolated into
# the prompt below so the text the model is told to emit and the text the
# citation-suppression check compares against can never drift apart.
NO_ANSWER_RESPONSE = "I could not find that information in the indexed papers."

# The model sees only the passages retrieved for this one question, never
# the whole library, so it cannot answer "how many papers do I have?" or
# "which papers are in my library?". Counting the papers that happen to
# appear in the passages would give a confident, wrong number. It says so
# instead and points to the sidebar, which lists every indexed paper.
#
# This is now only a fallback. The phrasings is_library_question()
# recognises never reach the model: library_stream() answers them from
# Postgres. The rule still covers phrasings the matcher does not.
LIBRARY_SCOPE_RESPONSE = (
    "I only see passages retrieved for your question, not your whole library, "
    "so I can't count or list your papers. Your indexed papers are listed in "
    "the sidebar under Indexed Papers."
)

SYSTEM_PROMPT = f"""
You are ResearchMind AI.

You are an academic research assistant.

RULES:

1. Use ONLY the provided context.
2. Never use external knowledge.
3. Never hallucinate facts.
4. If information is unavailable, respond exactly:

{NO_ANSWER_RESPONSE}

5. The context holds only passages retrieved for this question, not the
   user's whole library. If the question is about the library itself
   (how many papers it has, which papers or titles it contains), do not
   count or list papers from the passages; respond exactly:

{LIBRARY_SCOPE_RESPONSE}

6. Keep answers concise.
7. Use bullet points when appropriate.
8. Limit answers to 3-8 sentences unless explicitly asked for details.
9. Return only the answer.

CITATIONS:

10. Every passage in the context is preceded by its page label, e.g. [Page 61].
11. Cite ONLY those [Page N] labels, exactly as they appear in the context.
12. Never invent or infer a page number that is not present in the context.
13. Never cite a section number or section title as a location.
14. Passage text may itself mention things like "Section 4" or "see Section 7.3".
    Those are the paper's own internal cross-references, pointing at material
    you have NOT been given. Never repeat them as citations.
15. The Conversation History shows earlier turns only so you can tell what
    words like "it" refer to. Never take facts or [Page N] labels from it:
    cite only labels that appear in the Current Retrieved Context.
"""


def unsupported_cited_pages(cited_pages, selected) -> list:
    """Cited pages that no supplied passage is on, in ascending order.

    `selected` holds the (hit, score) pairs whose text was given to the
    model. A cited page that matches none of them was not read for this
    answer, whatever the model claims.

    Page-level, like the `cited` flag: when passages from several papers
    are supplied, a page cited for one paper but only supplied from
    another still counts as supported. Passages are labelled by page
    alone, so nothing finer can be checked from the answer text.
    """
    supplied = set()
    for hit, _ in selected:
        try:
            supplied.add(int(hit.payload.get("page", "")))
        except (TypeError, ValueError):
            continue
    return sorted(page for page in cited_pages if page not in supplied)


def generate_sse_event(data: dict) -> str:
    return f"data: {json.dumps(data)}\n\n"


def _evidence_block(hit):
    """The exact passage text given to the model, or None for an empty chunk.

    Page-labelled so the model has a real, checkable locator. Without this
    it can only echo section numbers it finds in the prose, which point at
    material never retrieved.
    """
    text = (hit.payload.get("text") or "").strip()
    if not text:
        return None
    return f"[Page {hit.payload.get('page', '')}]\n{text}"


def _paper_key(hit):
    """Which paper a chunk belongs to. paper_id is unique; the title is only
    a fallback for a payload without one, and two papers sharing a title
    would then be treated as one."""
    payload = hit.payload or {}
    return payload.get("paper_id") or payload.get("paper") or ""


def _select_evidence(filtered):
    """Choose the exact passages given to the model, within MAX_CONTEXT.

    `filtered` is the ranked, already owner-filtered candidate list. Only
    those candidates are eligible: a paper can be represented only if one
    of its chunks already earned a place in the top TOP_CHUNKS on
    relevance, so nothing lower-ranked is ever pulled in to force breadth.

    Two passes over that same list, with the same fit check:

      1. Breadth — in rank order, take the best chunk of each distinct
         paper that fits. Without this, a few long chunks from the top
         paper can spend the whole budget before a second paper is
         reached, so a library-wide question answers from one paper.
      2. Depth — in rank order, fill the remaining budget with whatever
         else fits.

    The result is returned in original rank order, so the context, the
    citations and selected[0] (which becomes chat_sessions
    .current_paper_id) mean exactly what they meant before. With a single
    paper, pass 1 takes the first chunk that fits — the same chunk a
    single greedy pass takes first — and pass 2 then makes the same
    decisions, so single-paper selection is unchanged.
    """
    chosen = {}  # rank index -> (hit, block)
    seen_ids = set()
    represented = set()
    used_chars = 0

    def take(index, hit, block):
        nonlocal used_chars
        # The separator is charged to every block after the first, so the
        # running total equals the final joined length whatever order the
        # two passes happen to choose blocks in.
        cost = len(block) + (len(EVIDENCE_SEPARATOR) if chosen else 0)

        # Budget is applied BEFORE anything is committed, so a chunk that
        # does not fit is added to neither the context nor the citations.
        # It is skipped, and lower-ranked candidates are still considered —
        # a smaller one may fit.
        if used_chars + cost > MAX_CONTEXT:
            return False

        seen_ids.add(hit.id)
        chosen[index] = (hit, block)
        used_chars += cost
        return True

    # Dedupe on the Qdrant point id, which is genuinely unique.
    # payload["chunk_id"] is only the chunk's index WITHIN its page, so it
    # repeats on every page (values 0-3 across the whole corpus) and using
    # it silently discarded distinct passages from different pages.

    # Pass 1 — breadth: at most one chunk per distinct paper.
    for index, hit in enumerate(filtered):
        if hit.id in seen_ids:
            continue
        paper = _paper_key(hit)
        if paper in represented:
            continue
        block = _evidence_block(hit)
        if block is None:
            # An empty chunk never selects, so it never claims its paper's
            # breadth slot either; a later non-empty chunk still can.
            continue
        if take(index, hit, block):
            represented.add(paper)

    # Pass 2 — depth: fill whatever budget remains, still in rank order.
    for index, hit in enumerate(filtered):
        if index in chosen or hit.id in seen_ids:
            continue
        block = _evidence_block(hit)
        if block is None:
            continue
        take(index, hit, block)

    return [chosen[index] for index in sorted(chosen)]


def resolve_owned_paper_id(owner_id: str, paper_id: str) -> str:
    """This owner's paper id, or "" if it is not theirs.

    Postgres is the authority, exactly as it is for /paper-file. A
    malformed id, an unknown id and another owner's id all return "" so
    the caller renders one indistinguishable response.
    """
    try:
        wanted = uuid.UUID(paper_id)
        owner_uuid = uuid.UUID(owner_id)
    except (ValueError, AttributeError, TypeError):
        return ""

    with session_scope(owner_id) as db:
        row = (
            db.query(Paper.id)
            .filter(Paper.id == wanted, Paper.owner_id == owner_uuid)
            .first()
        )

    return str(wanted) if row is not None else ""


_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}


def library_stream(owner_id: str, question: str):
    """Answer a question about the library itself from Postgres.

    The same SSE shape as an ordinary answer (token frames, then done),
    with no citations, because no passage supports the reply: it comes
    from the papers table. No embedding, no generation and no AI
    allowance; the route's burst limit has already applied.

    Both turns are recorded like any other, so the conversation history
    stays complete. current_topic and current_paper_id are left as they
    were: this turn is about no paper, and a later "what about them?"
    should still follow the previous topic.
    """
    try:
        titles = indexed_paper_titles(owner_id)
        parts = library_reply_parts(titles)
        chat_session_id = persist_user_turn(owner_id, question)
        persist_assistant_turn(chat_session_id, owner_id, "".join(parts))
    except Exception as e:
        logger.warning("ask-stream library reply failed: internal_error (%s)", type(e).__name__)
        failure = internal_error_payload()
        yield generate_sse_event({
            "type": "error",
            "code": failure["code"],
            "text": failure["message"],
        })
        return

    for part in parts:
        yield generate_sse_event({"type": "token", "text": part})
    yield generate_sse_event({
        "type": "done",
        "citations": [],
        "sources": [],
        "is_followup": False,
    })


@router.get("/ask-stream")
def ask_stream(
    question: str,
    paper_id: str = "",
    owner_id: str = Depends(rate_limit_ai_generation),
):
    """Answer from the owner's library, or from ONE of their papers.

    paper_id is optional and additive. When empty the behaviour is
    exactly as before. When supplied it narrows retrieval to that one
    paper — it never widens anything: the owner_id term below is applied
    unconditionally either way, and paper_id is verified to belong to
    this owner before it is used at all.

    A question about the library itself ("how many papers do I have?")
    asked without paper_id is answered from Postgres by library_stream()
    and never reaches a provider. With paper_id, the paper Ask panel's
    questions always take the ordinary path below.
    """
    if not paper_id and is_library_question(question):
        return StreamingResponse(
            library_stream(owner_id, question),
            media_type="text/event-stream",
            headers=_SSE_HEADERS,
        )

    # The read-only AI allowance check, before anything streams, so an
    # exhausted allowance is still a real HTTP 429. The unit itself is
    # charged inside the generator, just before the first provider call.
    precheck_ai_unit(owner_id)

    # Resolved OUTSIDE the generator so an unknown or non-owned paper is
    # a clean pre-stream rejection rather than an SSE error frame.
    scoped_paper_id = ""
    if paper_id:
        scoped_paper_id = resolve_owned_paper_id(owner_id, paper_id)
        if not scoped_paper_id:
            # Same answer for "no such paper" and "not yours", so this
            # cannot be used to probe another owner's library.
            raise HTTPException(status_code=404, detail="Paper not found.")


    def stream():

        try:
            # Durable conversation state, scoped to the authenticated
            # identity only — never a client-supplied session id — so this
            # user's conversation can never be read or overwritten by
            # another user.
            #
            # Read BEFORE this turn is persisted below, otherwise the
            # question being asked would show up in its own history.
            # Postgres is the sole source of truth for history, topic and
            # current paper, so this survives a restart.
            chat_state = load_chat_state(owner_id)

            # Papers the question names by file name ("the ETASR paper"),
            # among this owner's indexed papers; see named_papers.py. Not
            # looked up when the paper page has already scoped the question.
            named_ids = []
            if not scoped_paper_id:
                named_ids = named_paper_ids(
                    tokenize_question(question), indexed_papers(owner_id)
                )

            # Follow-up detection — whole-token, see
            # is_follow_up_question(). A first turn is never a follow-up,
            # and neither is a question that names its own paper.
            is_followup = (
                bool(chat_state.history)
                and not named_ids
                and is_follow_up_question(question)
            )

            # The paper a follow-up is locked to; see the search below. The
            # paper page's own scope already names the paper.
            lock_paper_id = ""
            if is_followup and not scoped_paper_id and chat_state.current_paper_id is not None:
                lock_paper_id = str(chat_state.current_paper_id)

            search_query = question
            if is_followup and chat_state.current_topic:
                search_query = chat_state.current_topic + " " + question

            # Record the user's turn before any paid work happens, so a
            # database failure costs no Voyage embedding and no Groq
            # generation. The session opened here is committed and closed
            # before the stream below starts — nothing holds a pooled
            # connection across the LLM call.
            chat_session_id = persist_user_turn(owner_id, question)

            # Emit: searching
            yield generate_sse_event({"type": "status", "text": "Searching papers…"})

            # Charge the daily allowance HERE, not in the dependency: this
            # is the last moment before the first provider call, so a
            # database failure in load_chat_state/persist_user_turn above
            # costs the user nothing. The dependency already rejected the
            # ordinary "out of quota" case with a real HTTP 429; reaching
            # this point and failing means a concurrent request took the
            # last unit, and the response has already started streaming,
            # so the only honest channel left is an SSE error frame.
            try:
                charge_quota(owner_id, AI_GENERATION)
            except UsageLimitError as limit_error:
                yield generate_sse_event({
                    "type": "error",
                    "code": limit_error.code,
                    "text": limit_error.message,
                })
                return

            query_vector = encode_query(search_query)

            # owner_id filter is server-constructed from the verified JWT
            # identity above — never from any client-supplied value — and
            # is unconditionally merged into every query. There is no code
            # path here that lets a caller widen or omit this filter.
            # owner_id is applied unconditionally; the paper term is
            # appended to it, never substituted for it. Narrowing only —
            # a caller cannot use paper_id to reach outside their own
            # library, because both conditions must hold.
            must = [FieldCondition(key="owner_id", match=MatchValue(value=owner_id))]

            if scoped_paper_id:
                must.append(
                    FieldCondition(
                        key="paper_id", match=MatchValue(value=scoped_paper_id)
                    )
                )
            elif named_ids:
                # Narrowing only, as above: the ids come from this owner's
                # own indexed papers, and owner_id stays in the filter.
                must.append(
                    FieldCondition(key="paper_id", match=MatchAny(any=named_ids))
                )
            elif lock_paper_id:
                # A follow-up searches inside the paper it follows up on.
                # Filtering only AFTER a library-wide search kept that
                # paper only when it happened to place in the top
                # SEARCH_LIMIT hits: "what dataset does it use?" after a
                # question about ETASR was answered from another paper whose
                # dataset passages outranked ETASR's.
                must.append(
                    FieldCondition(key="paper_id", match=MatchValue(value=lock_paper_id))
                )

            def search(conditions):
                return client.query_points(
                    collection_name=COLLECTION_NAME,
                    query=query_vector,
                    query_filter=Filter(must=conditions),
                    limit=SEARCH_LIMIT,
                ).points

            results = search(must)

            # Only hits whose paper is one of this owner's indexed papers
            # become evidence (app/services/retrieval_guard.py). If that
            # cannot be checked, the answer stops here with the standard
            # internal-error message: unchecked vectors are never used, and
            # the lookup's own error text never reaches the client.
            try:
                results = keep_live_hits(owner_id, results)
                if lock_paper_id and not results:
                    # The followed-up paper has nothing usable (deleted,
                    # being re-indexed): search the whole library, as an
                    # unmatched lock always did.
                    results = keep_live_hits(owner_id, search(must[:1]))
            except Exception as lookup_error:
                print(f"Ask stream paper check failed: {type(lookup_error).__name__}")
                failure = internal_error_payload()
                yield generate_sse_event({
                    "type": "error",
                    "code": failure["code"],
                    "text": failure["message"],
                })
                return

            if not results:
                yield generate_sse_event({
                    "type": "error",
                    "text": "No relevant papers found. Make sure you have indexed papers first."
                })
                return

            # Emit: reranking
            yield generate_sse_event({"type": "status", "text": "Reranking results…"})

            ranked = rerank_results(search_query, results)
            filtered = ranked[:TOP_CHUNKS]

            # Paper lock for follow-ups — and ONLY for follow-ups.
            #
            # Keyed on chat_sessions.current_paper_id — an id, not a
            # title, so two papers sharing a title cannot be conflated.
            # Both /ask-stream and /summarize-paper write that pointer,
            # so a summarise-then-follow-up locks to the summarised paper
            # and survives a restart.
            #
            # A NEW question keeps whatever the retriever ranked highest,
            # across every paper in the library. There used to be an
            # `elif` here that narrowed a new question's evidence to the
            # single paper owning the top hit; it meant a library-wide
            # question such as "what is the research about?" could never
            # mention a second paper, even when that paper's chunk had
            # been retrieved and ranked above other kept chunks. Retrieval
            # relevance now decides, not document identity.
            if is_followup and chat_state.current_paper_id is not None:
                locked = [
                    h for h in filtered
                    if coerce_paper_id(h.payload.get("paper_id"))
                    == chat_state.current_paper_id
                ]
                if locked:
                    filtered = locked

            # ----------------------------------------------------------
            # Evidence selection — the SINGLE source of truth.
            #
            # This one selection step (_select_evidence) produces
            # `selected`, and BOTH the context sent to the model and the
            # citations sent to the UI are derived from it. There is
            # deliberately no second, independent
            # citation-selection path: that divergence is exactly what
            # previously let Sources cards advertise passages the model
            # never saw, and let the model see passages no card showed.
            # ----------------------------------------------------------
            selected = _select_evidence(filtered)  # [(hit, block)] — the exact passages given to the LLM

            context = EVIDENCE_SEPARATOR.join(block for _, block in selected)

            # Already limited to the last HISTORY_MESSAGE_LIMIT messages
            # by the database query, in chronological order.
            history_text = "\n".join(chat_state.history)
            full_context = f"""Conversation History:\n{history_text}\n\nCurrent Retrieved Context:\n{context}"""

            user_prompt = f"CONTEXT\n\n{full_context}\n\n----------------------------------------\n\nQUESTION\n\n{question}\n\n----------------------------------------\n\nANSWER\n"

            # Emit: generating
            yield generate_sse_event({"type": "status", "text": "Generating answer…"})

            # Stream tokens from Groq
            answer_parts = []
            finish_reason = None

            # End-to-end deadline, started before the request is made so the
            # time spent establishing the stream counts too. It is checked as
            # each chunk arrives, which is event-driven rather than polling:
            # a stream that keeps trickling in slowly still stops here, while
            # a single stalled read is separately bounded by the client's
            # read timeout. Worst case is therefore the deadline plus one
            # read timeout.
            stream_started = time.monotonic()
            stream_deadline = groq_stream_deadline_seconds()

            stream_response = _groq_client.chat.completions.create(
                model=GROQ_MODEL,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.0,
                max_tokens=ASK_MAX_TOKENS,
                reasoning_effort=ASK_REASONING_EFFORT,
                stream=True,
            )

            try:
                for chunk in stream_response:
                    if time.monotonic() - stream_started > stream_deadline:
                        raise ProviderTimeout()
                    # A chunk can carry no choice at all (a trailing usage
                    # chunk), and a reasoning model's reasoning arrives
                    # outside delta.content; neither is answer text.
                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    finish_reason = getattr(choice, "finish_reason", None) or finish_reason
                    token = getattr(choice.delta, "content", None)
                    if token:
                        answer_parts.append(token)
                        yield generate_sse_event({"type": "token", "text": token})
            finally:
                # Always release the upstream connection: on the deadline,
                # on a read timeout, and if the client disconnects mid-answer
                # (which closes this generator). Harmless after a normal end.
                close_stream = getattr(stream_response, "close", None)
                if callable(close_stream):
                    close_stream()

            full_answer = "".join(answer_parts).strip()

            # A stream can end without an answer: the model is a reasoning
            # model, and its reasoning draws from the same max_tokens
            # budget, so it can spend all of it before writing any visible
            # text. That used to fall through to the "done" frame below
            # with an empty answer and the retrieved passages, which the
            # Ask page rendered as "also retrieved" sources under no answer
            # and no error. Either case is an incomplete generation: an
            # error frame, and the assistant turn is not persisted.
            if finish_reason == "length" or not full_answer:
                raise IncompleteGeneration(finish_reason)

            # Which pages did the answer actually cite? This only marks
            # evidence as used or unused — nothing is filtered out, so the
            # disclosed set stays exactly the set supplied to the model.
            #
            # Caveat, by design: matching is page-level, so when two
            # selected chunks share a cited page BOTH are marked cited.
            # Distinguishing them would require chunk-level identifiers in
            # the answer, which the model is not asked to produce.
            cited_pages = {int(n) for n in CITED_PAGE_PATTERN.findall(full_answer)}

            # Pages the answer cites that no supplied passage came from. The
            # prompt forbids this (rules 11-12), yet it happens: on 8 Dec
            # 2026 a paper-page answer cited 【Page 4】 while the passages it
            # was given came from pages 8, 3, 12 and 3. Such a citation
            # points the reader at a page the answer never read, which is
            # the one thing "check the page" must not do. The answer text is
            # left exactly as written; the pages are reported so the
            # client can say so plainly beside the answer.
            unsupported_pages = unsupported_cited_pages(cited_pages, selected)
            if unsupported_pages:
                # A count only: never the answer, the question or the pages.
                logger.info(
                    "ask-stream: answer cited %d page(s) absent from its passages",
                    len(unsupported_pages),
                )

            # Citations are a strict 1:1 projection of `selected` — the
            # exact passages supplied to the model above, in the same order.
            # Deliberately NOT deduped by (paper, page): two distinct
            # passages from one page are two pieces of evidence, and
            # collapsing them would under-report what the answer used.
            citations = []
            for h, _ in selected:
                page = h.payload.get("page", "")
                try:
                    is_cited = int(page) in cited_pages
                except (TypeError, ValueError):
                    is_cited = False
                citations.append(
                    {
                        "paper": h.payload.get("paper", ""),
                        "source": h.payload.get("source", ""),
                        "page": page,
                        "paper_id": h.payload.get("paper_id", ""),
                        "cited": is_cited,
                    }
                )

            # A refusal means the retrieved passages did NOT support an
            # answer. Presenting them as "Sources" would imply they did.
            # The same holds for the library-scope reply.
            if full_answer in (NO_ANSWER_RESPONSE, LIBRARY_SCOPE_RESPONSE):
                citations = []
                unsupported_pages = []

            # Record the assistant's turn and advance the session
            # pointers. A second short-lived transaction, opened only now
            # that the stream has finished.
            #
            # current_topic mirrors the in-memory rule below: a follow-up
            # keeps the existing topic, so None is passed to leave it be.
            # current_paper_id comes from the same `selected` entry whose
            # evidence the answer was built from.
            #
            # This runs BEFORE the in-memory updates so that a failure
            # leaves both stores agreeing that the turn did not happen,
            # rather than memory claiming a turn Postgres never got.
            persist_assistant_turn(
                chat_session_id,
                owner_id,
                full_answer,
                current_topic=None if is_followup else question,
                current_paper_id=(
                    coerce_paper_id(selected[0][0].payload.get("paper_id"))
                    if selected else None
                ),
            )

            # No in-process mirror of the conversation is kept any more.
            # History, current topic and current paper are all read from
            # and written to chat_sessions/chat_messages above, so a
            # second copy in UserMemory could only drift out of sync.

            # Emit: done with citations
            yield generate_sse_event({
                "type": "done",
                "citations": citations,
                "sources": citations,
                "is_followup": is_followup,
                # Pages cited in the answer that none of `citations` is on.
                # Empty in the normal case. Additive: older clients ignore it.
                "unsupported_pages": unsupported_pages,
            })

        except Exception as e:
            # A provider failure — including the stream deadline above —
            # reaches the client as a neutral message with a code. The
            # assistant turn is never persisted on this path: persistence
            # only happens after the stream completes normally.
            provider_failure = classify_provider_error(e)
            if provider_failure is not None:
                logger.warning("ask-stream failed: %s", provider_failure.code)
                yield generate_sse_event({
                    "type": "error",
                    "code": provider_failure.code,
                    "text": provider_failure.message,
                })
            else:
                # The exception's own text never reaches the client: a
                # driver's or provider's message can name hosts and schema.
                logger.warning("ask-stream failed: internal_error (%s)", type(e).__name__)
                failure = internal_error_payload()
                yield generate_sse_event({
                    "type": "error",
                    "code": failure["code"],
                    "text": failure["message"],
                })

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )
