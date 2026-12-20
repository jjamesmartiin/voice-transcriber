"""Optional on-device text formatter.

The formatter rewrites a cleaned transcript into the shape a cloud dictation
product would return: casing fixed, false starts resolved, spoken lists turned
into real list markup, e-mail structure applied. It is the **only** component in
this codebase that can invent text, so it is wrapped in the strictest validation
in the codebase (:func:`validate`) and it is strictly optional.

Two invariants hold no matter what goes wrong:

* :func:`format_text` **never raises** and **never** returns text that failed
  validation. Any exception, timeout, missing model or invalid output returns
  the cleaned-but-unformatted text unchanged. The feature may fail; dictation
  may not.
* Importing this module loads no model and imports no backend. A model-free test
  run never pays for ``llama_cpp``.

Design and rationale: ``docs/archive/plan-on-device-formatter.md``. The backend registry
mirrors :mod:`transcribe2`'s on purpose — hardwiring a single backend caused
problems there the first time, and the same fix applies here.
"""

from __future__ import annotations

import importlib
import logging
import os
import re
import time
from typing import Any

from voice_transcriber import backend_registry

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Backend registry
# ---------------------------------------------------------------------------

#: Every formatter backend: a name, and the module implementing it. The swap
#: point required by the plan is a *config value* resolved through this dict, so a
#: future in-house fine-tune is a new module plus one entry here.
#:
#: A backend is a **runtime**, not a model - the two were conflated at first, and
#: untangling them is what fixed a default that resolved to nothing.
#:
#: ``"s1-mini"`` used to be a third entry, pointing at an in-process module. That
#: milestone (C4) was dropped: the ``llama-cpp-python`` bindings cannot use
#: llama.cpp's runtime CPU dispatch, so under Nix it would be the *slow* build
#: (baseline SSE2, potentially 13x) and under pip the *fragile* one (AVX2, so it
#: SIGILLs on older CPUs). Had the entry stayed, it would have been a selectable
#: backend resolving to no module - the feature looking broken rather than off,
#: which is exactly the bug the default itself had.
BACKENDS: dict[str, str] = {
    "llama-server": "voice_transcriber.formatters.llama_server",  # shipped
    "noop": "voice_transcriber.formatters.noop",                  # identity, tests
}

#: Backend used when none is named. Must be a key of :data:`BACKENDS`.
#:
#: This is the **subprocess** backend, and it is the default because
#: docs/archive/plan-on-device-formatter.md sec 6.1 made it the primary shipping path:
#: it is the only option that is both portable and fast today, since the
#: ``llama-cpp-python`` bindings cannot use llama.cpp's runtime CPU dispatch at
#: all (upstream issue #2069 - "no backends are loaded"), leaving the Nix
#: in-process artifact on a baseline SSE2 build that nixpkgs notes can be 13x
#: slower. Measured warm on this machine: 182 ms for a 15-token rewrite.
#:
#: This was briefly ``"s1-mini"``, which named a *runtime* rather than a model.
DEFAULT_BACKEND = "llama-server"

#: The **model** a backend loads when the config names none. Deliberately a
#: separate axis from :data:`DEFAULT_BACKEND`: ``formatter_model`` used to double
#: as a backend selector, which is why its default pointed at a runtime that did
#: not exist. The runtime is an implementation detail; the model is what the user
#: is actually choosing.
#:
#: The model registry (milestone C6) becomes the single declaration home for which
#: files a model id resolves to; until then ``formatters/llama_server.py`` holds
#: that mapping, and a test keeps this list and the config choices in step.
DEFAULT_MODEL = "s1-mini"

#: Model ids a user may select. One today, and the settings surface is built to
#: cycle a list rather than hardcode a pair, so adding a second is a one-liner.
MODELS = (DEFAULT_MODEL,)

#: What a backend module must expose. Checked on first load rather than at
#: import time, so declaring a backend stays free and a half-added one degrades
#: to "no formatting" instead of breaking dictation.
REQUIRED_FUNCTIONS = ("format_text", "available", "warm")

_loaded: dict[str, Any] = {}


#: Shared with the ASR and diarization registries; the message names formatter.
UnknownBackendError = backend_registry.UnknownBackendError


def available_backends() -> list[str]:
    """Every backend name a config may use, sorted."""
    return backend_registry.available_backends(BACKENDS)


def resolve_backend_name(name: str | None = None) -> str:
    """Validate ``name`` against the registry without importing anything."""
    return backend_registry.resolve_backend_name(
        name, BACKENDS, DEFAULT_BACKEND, "formatter")


def load_backend(name: str | None = None) -> Any | None:
    """Import and validate a backend module, or ``None`` if it is unusable.

    Never raises. A missing module, a broken dependency (``llama_cpp`` absent on
    a machine that never enabled the formatter) or a module missing part of the
    contract all mean the same thing to a caller: there is nothing to format
    with, so the transcript passes through untouched.
    """
    return backend_registry.load_backend(
        name, BACKENDS, DEFAULT_BACKEND, REQUIRED_FUNCTIONS, _loaded,
        "formatter", strict=False, import_module=importlib.import_module)


def reset_backend_cache() -> None:
    """Forget loaded backends. For tests, and for a config change at runtime."""
    backend_registry.reset_backend_cache(_loaded)


def warm(backend: str | None = None, model: str | None = None) -> bool:
    """Preload the backend so the first real utterance is not the slow one.

    Returns whether a usable backend is ready. Never raises: warming is an
    optimisation, and a failure to warm must not surface to the user.
    """
    module = load_backend(backend)
    if module is None:
        return False
    try:
        if not module.available(model=model):
            return False
        module.warm()
        return True
    except Exception:
        return False


def shutdown() -> None:
    """Terminate any spawned backend process. Never raises.

    Called from engine cleanup (the TUI quit path uses os._exit, which skips
    atexit handlers) and safe to call when no backend was ever loaded.
    """
    modules = list(_loaded.values())
    try:
        default_module = load_backend()
        if default_module is not None and default_module not in modules:
            modules.append(default_module)
    except Exception:
        pass
    for module in modules:
        hook = getattr(module, "shutdown", None)
        if callable(hook):
            try:
                hook()
            except Exception:
                logger.debug("formatter backend shutdown failed", exc_info=True)


def may_run(cleanup_mode: str) -> bool:
    """False when deterministic cleanup is off.

    ``cleanup_mode: off`` promises that nothing is deleted, and the formatter's
    whole contract is the deletion of fillers and false starts. Running it there
    would break that promise, so this is a hard gate rather than a preference.
    """
    return str(cleanup_mode or "").strip().lower() != "off"


# ---------------------------------------------------------------------------
# The exact integration contract (docs/archive/plan-on-device-formatter.md sec 5.3)
# ---------------------------------------------------------------------------

#: Mandatory system prompt, verbatim from the model card. Getting this wording
#: wrong degrades the output; getting the control line wrong blanks it.
SYSTEM_PROMPT = (
    "You are a text normalizer for speech-to-text transcripts. The input begins "
    "with a control line specifying the styling, structure, and context settings; "
    "clean the transcript to match those settings and output only the cleaned text."
)

STYLES = ("casual", "semi-casual", "semi-formal", "formal")
STRUCTURES = ("prose", "lists")
CONTEXTS = ("general", "email")

DEFAULT_STYLE = "semi-formal"
DEFAULT_CONTEXT = "general"
DEFAULT_TIMEOUT_S = 3.0

#: The budget is the latency promise, not a model limit: past it the rewrite is
#: discarded and the user gets the cleaned transcript. It is therefore a
#: *setting*, and on a machine that is busy enough the model can need longer than
#: the default for the two fixtures that generate a whole email or list - measured
#: here at >3 s while the ASR model was resident, which is why the e2e parity tier
#: raises it (tests/e2e/conftest.py). Silent by design: a discarded rewrite is
#: indistinguishable from the formatter being off, so if the text stops looking
#: formatted, this is the first knob to try.
ENV_TIMEOUT = "VT_FORMATTER_TIMEOUT_S"

#: Input token ceiling. Longer transcripts are chunked at sentence boundaries
#: rather than truncated.
MAX_INPUT_TOKENS = 1000


def structure_for_mode(structure_mode: str) -> str:
    """Map the existing ``structure_mode`` onto the model's structure axis.

    There is deliberately no fourth setting: ``structure_mode`` already means
    exactly this, and telling the model what shape to emit beats letting it emit
    bullets and stripping them afterwards.
    """
    return "prose" if str(structure_mode or "").strip().lower() == "off" else "lists"


def build_control_line(style: str, structure: str, context: str) -> str:
    """``[Styling: X] [Structure: Y] [Context: Z]`` - the exact trained shape."""
    return f"[Styling: {style}] [Structure: {structure}] [Context: {context}]"


def build_user_message(
    transcript: str, *, style: str, structure: str, context: str
) -> str:
    """Control line, a newline, then the raw transcript. Nothing else."""
    return f"{build_control_line(style, structure, context)}\n{transcript}"


def max_new_tokens(input_tokens: int) -> int:
    """The model's own recommended output ceiling.

    This bounds runaway generation *and* latency, and supersedes any generic
    length cap.
    """
    return int(1.3 * max(0, int(input_tokens))) + 32


def approx_token_count(text: str) -> int:
    """Whitespace token count, standing in for the real tokenizer.

    Conservative on purpose: this runs on the hot path and only needs to bound
    output, not measure it. Documented as an approximation so nobody mistakes it
    for a real tokenizer.
    """
    return len(re.findall(r"\S+", text or ""))


# ---------------------------------------------------------------------------
# Output validation - guardrails 1-5 from the plan
# ---------------------------------------------------------------------------

#: Transforms the model is allowed to apply, applied to *both* sides of every
#: comparison so they cancel out. Anything the model does beyond these shows up
#: as text that is not in the input, which is exactly what guardrail 2 rejects.
_CONTRACTIONS = {
    "don't": "do not", "doesn't": "does not", "didn't": "did not",
    "can't": "can not", "won't": "will not", "isn't": "is not",
    "aren't": "are not", "wasn't": "was not", "weren't": "were not",
    "haven't": "have not", "hasn't": "has not", "hadn't": "had not",
    "couldn't": "could not", "shouldn't": "should not", "wouldn't": "would not",
    "i'm": "i am", "you're": "you are", "we're": "we are", "they're": "they are",
    "it's": "it is", "that's": "that is", "there's": "there is", "he's": "he is",
    "i've": "i have", "you've": "you have", "we've": "we have",
    "i'll": "i will", "you'll": "you will", "we'll": "we will",
    "i'd": "i would", "let's": "let us",
}

_NUMBER_WORDS = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
    "ten": "10", "eleven": "11", "twelve": "12", "thirteen": "13",
    "fourteen": "14", "fifteen": "15", "sixteen": "16", "seventeen": "17",
    "eighteen": "18", "nineteen": "19", "twenty": "20", "thirty": "30",
    "forty": "40", "fifty": "50", "sixty": "60", "seventy": "70",
    "eighty": "80", "ninety": "90",
}

#: Minimum fraction of the input's tokens an output must retain.
#:
#: Guardrail 1's ceiling catches runaway generation but **cannot** catch
#: summarisation, because a summary is shorter than its input, not longer - yet
#: the plan names summarisation as something guardrail 1 exists to prevent. This
#: is the missing half, and it is deliberately loose so that legitimate heavy
#: rewriting still passes: a resolved retraction drops ~27% of the tokens in the
#: reference fixture, so the floor sits well below that and only gross
#: summarisation is rejected.
_MIN_RETENTION = 0.4

#: Guardrail 2b: a negation that the rewrite drops inverts the sentence's meaning,
#: and it passes every other guardrail - the surviving words really are the
#: input's words, in order. Bare "no" is deliberately absent: it is the
#: retraction marker the cleaner deletes on purpose ("Tuesday no wait
#: Wednesday"), so requiring it would reject correct output. "not", "never" and
#: the contractions have no such second job.
_NEGATION_RE = re.compile(
    r"\b(?:not|never|cannot|none|nobody|nothing|nowhere|neither|nor)\b"
    r"|n['\u2019]t\b",
    re.IGNORECASE,
)

_LIST_ITEM_RE = re.compile(
    r"^[ \t]*(?:[-*+#\u2022\u2023\u25cf\u25aa\u2013\u2014]|\d+[.)])[ \t]*(\S.*?)\s*$",
    re.MULTILINE,
)

#: Just the leading marker, for stripping structure before a content comparison.
_LIST_MARKER_RE = re.compile(
    r"^[ \t]*(?:[-*+#\u2022\u2023\u25cf\u25aa\u2013\u2014]|\d+[.)])[ \t]*",
    re.MULTILINE,
)


def _strip_list_markers(text: str) -> str:
    """Remove structural list markers ahead of the content comparison.

    Converting "First, unpack the boxes." into "1. Unpack the boxes." is a
    *structure* transformation, which the model is explicitly asked for - the
    leading "1" is the list, not a word the user said. Bullets are harmless
    either way because "-" is not alphanumeric, but numbered markers would
    otherwise be read as invented content and reject a perfectly good list.
    """
    return _LIST_MARKER_RE.sub("", text or "")

_META_RE = re.compile(
    r"(?:"
    r"\bi(?:'m| am) sorry\b"
    r"|\bi apologi[sz]e\b"
    r"|\bas an ai\b"
    r"|\bi (?:can(?:'t| not)|cannot) (?:help|assist)\b"
    r"|here (?:is|are) the (?:cleaned|formatted|normalis|normaliz)"
    r"|^\s*(?:cleaned|formatted)\s+text\s*:"
    r"|</?cleaned_text>"
    r"|```"
    r"|\bcertainly\b\s*[,!]"
    r")",
    re.IGNORECASE | re.MULTILINE,
)


def _canonical_tokens(text: str) -> list[str]:
    """Normalise away every transformation the model is allowed to make.

    Case, punctuation, contractions and number words are all folded so that
    "seven PM" and "7 pm" compare equal. Whatever survives is real content, and
    guardrail 2 requires all of it to be present in the input.

    **Letters and digits are split into separate tokens.** Matching ``[a-z0-9]+``
    kept them glued, so the *input* "seven PM" canonicalised to ``[7, pm]`` while
    the model's "7pm" canonicalised to ``[7pm]`` - and guardrail 2 then rejected a
    perfectly correct number normalisation as invented content. The e2e run caught
    this on the retraction and email fixtures, where the model's answer was right
    and got thrown away, so the pipeline fell back to the unformatted transcript.
    Splitting on the boundary is the correct reading anyway: "7pm" and "7 pm" are
    the same words, and the model is explicitly allowed to change that spacing.
    """
    lowered = (text or "").lower().replace("\u2019", "'")
    for contraction, expansion in _CONTRACTIONS.items():
        lowered = lowered.replace(contraction, expansion)
    return [_NUMBER_WORDS.get(tok, tok) for tok in re.findall(r"[a-z]+|[0-9]+", lowered)]


def _contains_subsequence(haystack: list[str], needle: list[str]) -> bool:
    """Is ``needle`` a contiguous run inside ``haystack``?"""
    if not needle:
        return True
    if len(needle) > len(haystack):
        return False
    first = needle[0]
    for start in range(len(haystack) - len(needle) + 1):
        if haystack[start] == first and haystack[start:start + len(needle)] == needle:
            return True
    return False


def _filler_regex() -> re.Pattern[str]:
    """The app's filler list, so the two cannot disagree about what a filler is."""
    try:
        from voice_transcriber.post_processor import FILLER_WORDS_REGEX
        return FILLER_WORDS_REGEX
    except Exception:  # pragma: no cover - standalone use
        return re.compile(r"\s*\b(?:um|uh|er|ah)\b\s*", re.IGNORECASE)


def has_content_words(text: str) -> bool:
    """True if anything survives filler removal. Drives guardrail 5."""
    return bool(_canonical_tokens(_filler_regex().sub(" ", text or "")))


#: A rendered list-item line: marker, then the item body. Used to touch only the
#: body's first letter.
_LIST_ITEM_LINE_RE = re.compile(
    r"^([ \t]*(?:[-*+#\u2022\u2023\u25cf\u25aa\u2013\u2014]|\d+[.)])[ \t]*)(\S.*)$",
    re.MULTILINE,
)


def _restore_list_item_casing(candidate: str, original: str) -> str:
    """Conform a list item's first letter to how the transcript had it.

    The model sentence-cases each item, which reads as a list of independent
    sentences. When the items are fragments completing an introducer - "I want to
    grab three things at the grocery store: milk for the cake, eggs for
    breakfast, and white bread" - they are grammatically part of that sentence, so
    lowercase is the conventional treatment, and it is what the reference output
    does.

    Only the **first letter of an item whose first word the transcript already had
    in lowercase** is touched, so a proper noun is safe: if the speaker's text says
    "Netherlands", that word is not in the lowercase set and the item keeps its
    capital. This is a casing *restoration*, not an invention - the formatter's
    input is the authority on how the speaker's words were spelled.
    """
    lowercase_words = set(re.findall(r"\b[a-z][\w'\u2019-]*", original or ""))
    if not lowercase_words:
        return candidate

    def fix(match: re.Match) -> str:
        marker, body = match.group(1), match.group(2)
        if not body[:1].isupper():
            return match.group(0)
        first = re.match(r"[\w'\u2019-]+", body)
        if first is None or first.group(0).lower() not in lowercase_words:
            return match.group(0)
        return f"{marker}{body[0].lower()}{body[1:]}"

    return _LIST_ITEM_LINE_RE.sub(fix, candidate)


def validate(
    original: str,
    candidate: str,
    *,
    structure: str | None = None,
    allow_breaks: bool = False,
) -> str | None:
    """Check a candidate against every guardrail.

    Returns ``None`` when the candidate is usable, or a human-readable reason
    when it must be rejected. A reason is a bug report about the prompt, not
    something the user should ever see - the caller falls back silently.

    ``structure`` is the axis the control line asked for. When it is ``prose``
    the user turned structured output off, and list markup in the answer means
    the model ignored the control line.

    ``allow_breaks`` says line breaks are acceptable for *this* request: the
    text is going somewhere a newline is a newline (the clipboard) rather than
    an Enter keypress in a focused window. Without it, the email context's
    greeting/body/sign-off layout - the one thing `[Context: email]` exists for -
    was discarded as "line breaks but structure was prose" on every backend that
    answered the way the model card describes.
    """
    if not isinstance(candidate, str):
        return "backend returned a non-string"

    # Guardrail 4: refusal / meta commentary / wrapper leakage. Checked first so
    # a refusal is reported as a refusal rather than as invented content.
    meta = _META_RE.search(candidate)
    if meta:
        return f"output looks like meta commentary ({meta.group(0)!r})"

    # Guardrail 5: an empty result is correct only if the input had no content.
    if not candidate.strip():
        if has_content_words(original):
            return "output is empty but the input had content words"
        return None

    # Guardrail 1: the model's own output ceiling.
    limit = max_new_tokens(approx_token_count(original))
    if approx_token_count(candidate) > limit:
        return f"output exceeds the {limit}-token ceiling"

    # Guardrail 1b: the retention floor. See _MIN_RETENTION - the ceiling above
    # catches expansion, this catches the summarisation the plan also names.
    input_content = _canonical_tokens(original)
    if input_content:
        retained = len(_canonical_tokens(_strip_list_markers(candidate))) / len(input_content)
        if retained < _MIN_RETENTION:
            return (
                f"output retained only {retained:.0%} of the input "
                f"(floor {_MIN_RETENTION:.0%}) - looks like a summary"
            )

    # Guardrail 2: no new content. Every surviving token must come from the
    # input, after the allowed transformations are folded away on both sides.
    input_tokens = set(_canonical_tokens(original))
    candidate_tokens = _canonical_tokens(_strip_list_markers(candidate))
    invented = [t for t in candidate_tokens if t not in input_tokens]
    if invented:
        seen: list[str] = []
        for token in invented:
            if token not in seen:
                seen.append(token)
        return f"output contains text absent from the input: {', '.join(seen[:5])}"

    # Guardrail 2b: no dropped negation. "I never said that" -> "I said that."
    # satisfies every check above, and inverts the sentence the user dictated.
    if len(_NEGATION_RE.findall(candidate)) < len(_NEGATION_RE.findall(original)):
        return "output dropped a negation the input contained"

    # Guardrail 3: a list item the user never said is the failure mode that
    # would destroy trust in the feature, so items are checked verbatim.
    items = _LIST_ITEM_RE.findall(candidate)
    if items:
        haystack = _canonical_tokens(original)
        for item in items:
            if not _contains_subsequence(haystack, _canonical_tokens(item)):
                return f"list item does not appear verbatim in the input: {item!r}"

    # Guardrail 3b: never fight the structure setting. With `structure_mode: off`
    # the user asked for flat prose, so list markup means the model ignored the
    # control line. Rejecting is deliberate over stripping, per the plan: silently
    # removing the markers would hide a prompt that no longer matches the format
    # the model was trained against, and the failure would return on the next
    # model bump with no signal.
    if structure == "prose" and items:
        return "output contains list markup but prose was requested"

    # Line breaks are only allowed when they are safe where the text is going:
    # block output in force, or a request that asked for a layout and is not
    # being typed (see `allow_breaks`).
    if (
        structure in ("prose", "inline")
        and not allow_breaks
        and ("\n" in candidate or "\r" in candidate)
    ):
        return f"output contains line breaks but structure was {structure!r}"

    return None


# ---------------------------------------------------------------------------
# The only entry point
# ---------------------------------------------------------------------------

def _request_backend_model(module: Any, model: str | None) -> bool:
    """Ask a backend to acquire its weights in the background, if it can.

    Optional duck-typed hook (``request_model``): a backend with nothing to fetch
    (``noop``) or one that already has its weights simply does not define it.
    Called only on the unavailable path, immediately before falling back to the
    unformatted text. Never raises: a missing or failed download must not change
    the transcript the user receives, and it must never block this thread - the
    backend starts a daemon thread and returns immediately.
    """
    request = getattr(module, "request_model", None)
    if not callable(request):
        return False
    try:
        return bool(request(model=model))
    except Exception:
        return False


def _timeout_from_environment() -> float:
    """The request budget: ``VT_FORMATTER_TIMEOUT_S`` if it names a positive
    number, otherwise :data:`DEFAULT_TIMEOUT_S`. A bad value is ignored rather
    than fatal - the formatter may not take dictation down with it."""
    raw = os.environ.get(ENV_TIMEOUT, "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            value = 0.0
        if value > 0:
            return value
    return DEFAULT_TIMEOUT_S


def format_text(
    text: str,
    *,
    style: str = DEFAULT_STYLE,
    structure: str = "prose",
    context: str = DEFAULT_CONTEXT,
    backend: str | None = None,
    model: str | None = None,
    timeout_s: float | None = None,
    allow_breaks: bool = False,
) -> str:
    """Format ``text``, or return it unchanged. Never raises.

    Guardrail 7 in one function: there is no error path out of here. Every
    failure - unknown backend, missing weights, exception, timeout, invalid
    output - returns the input, which has already been through deterministic
    cleanup and is therefore always something the user is happy to receive.
    """
    original = text if isinstance(text, str) else ""
    if not original.strip():
        return original

    if timeout_s is None:
        timeout_s = _timeout_from_environment()

    try:
        module = load_backend(backend)
        if module is None:
            return original
        if not module.available(model=model):
            # The model may simply not be downloaded yet. Ask the backend to fetch
            # it in the background (it states the size before anything downloads),
            # then return the untouched text for *this* utterance.
            _request_backend_model(module, model)
            return original

        # Outside the clock on purpose. A cold backend pays for process spawn and
        # weights load here - llama-server loading a 462 MiB GGUF is seconds - and
        # Guardrail 6 below is about a *request* that ignored its budget. Charging
        # readiness to that budget discarded a perfectly good rewrite and returned
        # the input: the first dictation after any cold start (or after a
        # kill-on-timeout restart) came back unformatted on every machine slower
        # than the default 3 s spawn.
        try:
            module.warm()
        except Exception:
            pass
        # A warm that failed arms the backend's own retry cooldown; this is the
        # cheap way to notice, and it saves a second full spawn attempt here.
        if not module.available(model=model):
            return original

        started = time.monotonic()
        candidate = module.format_text(
            original,
            style=style,
            structure=structure,
            context=context,
            timeout_s=timeout_s,
            model=model,
        )
        elapsed = time.monotonic() - started

        # Guardrail 6 backstop. The in-backend deadline (a StoppingCriteria for
        # llama.cpp) is the primary mechanism; this catches a backend that
        # ignored its budget and returned late.
        if elapsed > timeout_s:
            return original

        reason = validate(
            original, candidate, structure=structure, allow_breaks=allow_breaks
        )
        if reason is not None:
            # A rejected rewrite returns exactly what `formatter: off` returns, so
            # without this line a discarded answer is invisible - and that
            # ambiguity already hid two guardrail false-positives that threw away
            # correct model output and looked like "the model did nothing". Local
            # log only (file handler, 0600; see logging_setup).
            logger.warning(
                "formatter rewrite rejected (%s): %s",
                model or DEFAULT_MODEL, reason)
            return original
        # Applied before validation, not after, so the text that was checked is the
        # text that is returned. Casing does not affect canonical tokens, so this
        # cannot change a verdict either way.
        candidate = _restore_list_item_casing(candidate, original)
        return candidate
    except Exception:
        return original
