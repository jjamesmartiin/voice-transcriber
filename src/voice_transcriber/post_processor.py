#!/usr/bin/env python3
"""
High-Speed Speech Transcription Post-Processor.
Fixes common ASR artifacts, disfluencies, and punctuation errors:
- False period boundary splitting before conjunctions (". and" -> ", and")
- Stuttered word repetitions across punctuation ("about. about" -> "about", "a. a" -> "a")
- Dangling prepositions, articles, and determiners ("put a. period" -> "put a period")
- Discourse marker over-punctuation ("So. I think" -> "So, I think")
- Incomplete clause links ("thing was. something" -> "thing was something")
- ASR hallucination scrubbing ("Thanks for watching", trailing ". you", ". bye")
"""

import os
import sys
import re
import json
import logging
from pathlib import Path
from typing import Any

# Dictionary/contextual-rule fires are logged at DEBUG so a misfire is visible
# (VT_LOG_LEVEL=DEBUG) without adding a flag or paying a cost when it is off:
# the root level is WARNING by default (logging_setup.DEFAULT_LEVEL).
logger = logging.getLogger(__name__)

_current_mod = sys.modules.get(__name__)
if _current_mod is not None:
    sys.modules.setdefault("post_processor", _current_mod)
    sys.modules.setdefault("voice_transcriber.post_processor", _current_mod)

# Precompiled hallucination patterns
HALLUCINATION_PATTERNS = [
    re.compile(r"\bthanks?\s+(for\s+)?watching[.!?,]*\b", re.IGNORECASE),
    re.compile(r"\bthank\s+you\s+for\s+watching[.!?,]*\b", re.IGNORECASE),
    re.compile(r"\bsubtitles\s+by\s+.*$", re.IGNORECASE),
    re.compile(r"\bplease\s+subscribe[.!?,]*\b", re.IGNORECASE),
    re.compile(r"={2,}[^=\n]+={2,}[.?!]*", re.IGNORECASE),
]

# Standalone single-word noise hallucinations on short audio clips
STANDALONE_SHORT_HALLUCINATIONS = re.compile(
    r"^\s*(you|bye|thank\s+you|thanks|subtitles|shh+|ptl)\s*[.?!]*$", re.IGNORECASE
)

# Words that can never grammatically end an English sentence / clause
DANGLING_WORDS_REGEX = re.compile(
    r"\b("
    r"a|an|the|my|your|his|her|our|their|its|this|that|these|those|"
    r"of|to|in|for|with|on|at|from|by|about|into|through|during|below|between|under|without|"
    r"and|or|but|because|if|while|since|until|unless|"
    r"very|too|quite|really|such|more|less|most|least|"
    r"several|multiple|few|many|some|another|each|every|"
    r"is|are|was|were|be|been|being|have|has|had|can|could|would|should|shall|will|might|must"
    r")\s*[.?!]\s+([a-zA-Z])",
    re.IGNORECASE
)

# Common conversational discourse starters
DISCOURSE_STARTERS_REGEX = re.compile(
    r"(^|(?<=[.?!]\s))(yeah|yes|no|so|well|okay|ok|sure|right|actually|meanwhile|anyway|anyways)\s*[.]\s+([a-zA-Z])",
    re.IGNORECASE
)

# Repeated words across period/dash (e.g. "about. about", "might. Might", "a. a")
# Note: we do NOT collapse words across commas (e.g. "two, two", "no, no", "really, really")
# because those are natural spoken repetitions or number enumerations.
STUTTER_PUNCT_REGEX = re.compile(
    r"\b([a-zA-Z]+)\s*[.-]+\s+(?i:\1)\b"
)

# High-confidence repeated words without punctuation (e.g. "the the", "a a", "in in", "about about", "might might")
STUTTER_DIRECT_REGEX = re.compile(
    r"\b("
    r"a|an|the|my|your|our|their|this|"
    r"in|on|at|to|for|from|with|by|of|about|into|"
    r"might|can|could|will|would|should|must|is|was|are|were|"
    r"and|or|but|so|because|if|we|i|you|he|she|they"
    r")\s+\1\b",
    re.IGNORECASE
)

_STUTTER_DIRECT_WORDS = frozenset({
    "a", "an", "the", "my", "your", "our", "their", "this",
    "in", "on", "at", "to", "for", "from", "with", "by", "of", "about", "into",
    "might", "can", "could", "will", "would", "should", "must", "is", "was", "are", "were",
    "and", "or", "but", "so", "because", "if", "we", "i", "you", "he", "she", "they"
})

STUTTER_PROTECTED_WORDS = frozenset({
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
    "nineteen", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety",
    "hundred", "thousand", "million", "billion",
    "no", "yes", "really", "very", "bye", "hear", "now", "never", "again", "too", "so", "oh", "that"
})

#: Words a sentence practically never ends on. A full stop after one of these
#: is a pause, even when a capital follows it. Any other word can end a sentence.
NEVER_ENDS_SENTENCE = frozenset({
    "a", "an", "the", "my", "your", "our", "their", "its", "every",
    "and", "or", "but", "because", "if", "unless", "of", "very", "i",
    "to", "another",
})

_LETTERS_BEFORE_REGEX = re.compile(r"(?:\b[a-zA-Z]\b[\s.-]+)+$")
_LETTERS_AFTER_REGEX = re.compile(r"(?:[\s.-]+[a-zA-Z]\b(?!'))+")

def _is_spelled_letter(m: re.Match) -> bool:
    """True when the repeated letter is part of a spelled word ("s. s. h.")."""
    before = _LETTERS_BEFORE_REGEX.search(m.string[max(0, m.start() - 60):m.start()])
    after = _LETTERS_AFTER_REGEX.match(m.string, m.end())
    others = re.findall(r"[a-z]", ((before.group(0) if before else "") + (after.group(0) if after else "")).lower())
    # "a" and "i" are words, so they alone do not make a spelling.
    return bool(others) and not {m.group(1).lower(), *others} <= {"a", "i"}

def _collapse_stutter_punct(m: re.Match) -> str:
    w = m.group(1)
    if len(w) == 1 and _is_spelled_letter(m):
        return m.group(0)
    if w.lower() in STUTTER_PROTECTED_WORDS:
        return m.group(0)
    # "connect it. It should" is two sentences, not a repeated word.
    if m.group(0)[-len(w)].isupper() and w.lower() not in NEVER_ENDS_SENTENCE:
        return m.group(0)
    return w

def _check_stutters(text_lower: str) -> tuple[bool, bool]:
    has_punct_cand = False
    has_direct = False
    prev = ""
    for w in text_lower.split():
        w_clean = w.strip(".,!?:;\"'()[]{}")
        if w_clean and w_clean == prev:
            if w_clean not in STUTTER_PROTECTED_WORDS:
                has_punct_cand = True
            if w_clean in _STUTTER_DIRECT_WORDS:
                has_direct = True
        prev = w_clean
    return has_punct_cand, has_direct

# Preposition compound stutters (e.g. "into in to" -> "into", "in to into" -> "into", "onto on to" -> "onto")
PREPOSITION_COMPOUND_STUTTER_REGEX = re.compile(
    r"\b(into\s+in\s+to|in\s+to\s+into|onto\s+on\s+to|on\s+to\s+onto)\b",
    re.IGNORECASE
)

# Coordinating conjunctions following a period
COORD_CONJUNCTIONS_REGEX = re.compile(
    r"[.]\s+(and|or|but|so|yet|nor)\b",
    re.IGNORECASE
)

# Spoken Unix paths, IP addresses and CIDR subnets.
#   "slash etc slash nixos"                 -> "/etc/nixos"
#   "10 dot 0 dot 0 dot 0 slash 24"          -> "10.0.0.0/24"
# NOTE: the path pattern must NOT consume trailing whitespace, otherwise the
# next word is glued on ("... slash nixos now" -> "/etc/nixosnow").
SPOKEN_PATH_REGEX = re.compile(
    r'\b(?:slash\s+[a-zA-Z0-9_.-]+)(?:\s+slash\s+[a-zA-Z0-9_.-]+)+',
    re.IGNORECASE,
)
SPOKEN_IP_REGEX = re.compile(
    r'\b(\d{1,3}(?:\s+dot\s+\d{1,3})+)(?:\s+slash\s+(\d{1,2}))?\b',
    re.IGNORECASE,
)
# Bare CIDR suffix already attached to a digit ("10.0.0.0 slash 24").
SPOKEN_SUBNET_REGEX = re.compile(r'(?<=\d)\s+slash\s+(\d{1,2})\b', re.IGNORECASE)

def _path_repl(m: re.Match) -> str:
    segments = re.findall(r'slash\s+([a-zA-Z0-9_.-]+)', m.group(0), flags=re.IGNORECASE)
    # Path segments are case-sensitive and dictated lowercase; the dictionary has
    # already run, so undo any proper-noun capitalisation it applied ("NixOS" ->
    # "/etc/nixos"). Put a mixed-case path in the dictionary if you need it.
    return "/" + "/".join(s.lower() for s in segments)


# "tilde slash dot ssh" -> "~/.ssh". "tilde" is not an everyday word, so a
# single segment is enough here, unlike the bare-"slash" path pattern above.
SPOKEN_HOME_PATH_REGEX = re.compile(
    r'\btilde\s+slash\s+(?:dot\s+|\.)?[a-zA-Z0-9_-]+'
    r'(?:\s+slash\s+(?:dot\s+|\.)?[a-zA-Z0-9_-]+)*',
    re.IGNORECASE,
)


def _home_path_repl(m: re.Match) -> str:
    parts = []
    for dot, name in re.findall(r'slash\s+(dot\s+|\.)?([a-zA-Z0-9_-]+)',
                                m.group(0), flags=re.IGNORECASE):
        name = name.lower()
        if dot and name == "cube":  # how "~/.kube" is heard
            name = "kube"
        parts.append(("." if dot else "") + name)
    return "~/" + "/".join(parts)


def _ip_repl(m: re.Match) -> str:
    ip = re.sub(r'\s+dot\s+', '.', m.group(1), flags=re.IGNORECASE)
    if m.group(2):
        return f"{ip}/{m.group(2)}"
    return ip


def clean_spoken_paths(text: str) -> str:
    """Converts spoken Unix paths, IP addresses and CIDR subnets to symbols."""
    if not text:
        return text
    low = text.lower()
    if "slash" not in low and " dot " not in low:
        return text
    text = SPOKEN_HOME_PATH_REGEX.sub(_home_path_repl, text)
    text = SPOKEN_IP_REGEX.sub(_ip_repl, text)
    text = SPOKEN_SUBNET_REGEX.sub(r'/\1', text)
    text = SPOKEN_PATH_REGEX.sub(_path_repl, text)
    return text

# ASR phonetic mis-hearings of the "AI" acronym (e.g. "a eyes" -> "AI").
# ASR models sometimes transcribe spoken "AI" as "a eyes" / "an eyes".
# Both are ALWAYS ungrammatical English ("a"/"an" can never precede the plural
# "eyes"), so they're safe to collapse back to the acronym. "an eye" is NOT
# included (valid English: "an eye for an eye"), nor is "a eye" (many speakers
# casually say "a eye" meaning "an eye").
AI_MISHEARINGS_REGEX = re.compile(
    r"\b(?:a|an)\s+eyes\b",
    re.IGNORECASE
)

# Stray single-consonant microphone click/onset clipping at start of utterance (e.g. "t needs" -> "needs")
LEADING_STRAY_T_REGEX = re.compile(
    r"^\s*(?:t|\x27t)\s+(needs\b)",
    re.IGNORECASE
)

# The recognizer can write "tea" as the letter "T". Only an errand phrasing that
# ends the clause is rewritten, so "solve to get T" and "get T shirts" stay.
SPOKEN_TEA_REGEX = re.compile(r"\b((?:[Gg]o|[Aa]fter that,?) get) T(?=\s*(?:[.!?]|$))")

# Calendar month names. A capitalized month immediately followed by a day number is
# part of a date and is never decapitalized mid-sentence ("my birthday is June
# 23rd", not "june 23rd").
_MONTH_NAMES = (
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)

_WEEKDAYS = (
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    "tues", "thurs", "weds",
)
_MONTH_DAY_FOLLOW_REGEX = re.compile(r"\d{1,2}(?:st|nd|rd|th)?$", re.IGNORECASE)

# Common technical acronyms & proper nouns to preserve casing mid-sentence
TECHNICAL_ACRONYMS_AND_PROPER_NOUNS = {
    "I", "vLLM", "NixOS", "PyTorch", "Python", "GitHub", "Git", "WSLg",
    "CPU", "GPU", "RAM", "VRAM", "HDMI", "ALSA", "PipeWire", "PortAudio",
    "REST", "API", "LLM", "SLM", "ASR", "JSON", "YAML", "ONNX", "VM", "Cohere",
    "Whisper", "Qwen", "Linux", "Windows", "CUDA", "ID", "UI", "TUI", "CLI",
    "OK", "IP", "URL", "HTTP", "HTTPS", "SSD", "NVMe", "USB", "PCIe", "BIOS",
    "JK", "DF", "Deepseek", "DeepSeek"
}

MID_SENTENCE_CAP_REGEX = re.compile(r"(?<![.!?\n])\s+([A-Z][a-zA-Z0-9_-]+)")
_UPPERCASE_CHAR_REGEX = re.compile(r"[A-Z]")
MID_SENTENCE_BOUNDARY_REGEX = re.compile(r"[.?!]\s+[a-zA-Z]")


#: Determiners, pronouns, auxiliaries and the most common verbs: the words ASR
#: tends to capitalise mid-sentence for no reason. Everything *not* in here is
#: assumed to be capitalised on purpose (a name, a brand, a product), because
#: lowercasing a real name ("sarah", "gitea") damages the very text the user is
#: about to send.
COMMON_MID_SENTENCE_WORDS = {
    "like", "this", "that", "these", "those", "then", "there", "their", "they",
    "when", "where", "why", "how", "who", "which", "what", "if", "and", "but",
    "or", "so", "for", "from", "with", "about", "because", "though", "although",
    "since", "while", "during", "after", "before", "above", "below", "over",
    "under", "between", "into", "onto", "upon", "within", "without", "against",
    "through", "across", "along", "behind", "beyond", "near", "off", "out", "up",
    "down", "not", "no", "yes", "very", "really", "just", "only", "also", "now",
    "here", "is", "are", "was", "were", "be", "been", "being", "am", "do", "does",
    "did", "have", "has", "had", "will", "would", "can", "could", "should",
    "might", "must", "shall", "want", "need", "let", "make", "get", "take", "go",
    "come", "see", "know", "think", "say", "tell", "use", "try", "look", "put",
    "give", "find", "work", "play", "start", "stop", "keep", "help", "check", "fix",
    # Determiners and pronouns
    "the", "a", "an", "it", "its", "we", "you", "he", "she", "him", "her", "his",
    "hers", "us", "me", "my", "mine", "our", "ours", "your", "yours", "them",
    "theirs", "whom", "whose", "all", "any", "some", "more", "most", "much",
    "many", "few", "other", "another", "such", "same", "each", "every", "both",
    "either", "neither", "than", "too", "even", "still", "yet", "again", "once",
    "twice", "today", "tonight", "tomorrow",
    # The verbs that turn up capitalised mid-sentence most often.
    "went", "got", "made", "came", "saw", "took", "knew", "thought", "said", "told",
    "looked", "used", "tried", "gave", "found", "worked", "started", "stopped",
    "kept", "helped", "checked", "fixed", "called", "send", "sent", "read", "write",
    "wrote", "run", "ran", "move", "moved", "add", "added", "change", "changed",
    "show", "showed", "wait", "waited", "ask", "asked", "answer", "answered",
    "seems", "seem", "looks", "wants", "wanted", "needs", "needed",
    # Their inflections, which ASR capitalises just as often.
    "asks", "goes", "going", "gets", "getting", "makes", "making", "takes",
    "taking", "sees", "seeing", "says", "saying", "tells", "telling", "thinks",
    "thinking", "knows", "knowing", "works", "working", "plays", "played",
    "playing", "stops", "doing", "having", "puts", "putting", "lets",
    "uses", "tries", "reads", "writes", "runs", "running", "coming", "moves",
    "adds", "changes", "shows", "waits",
}

def normalize_mid_sentence_casing(text: str) -> str:
    """
    Decapitalizes words appearing mid-sentence without preceding sentence-ending punctuation,
    unless the word is a recognized acronym or proper noun.
    """
    if not text or not _UPPERCASE_CHAR_REGEX.search(text, 1):
        return text

    def _replace_mid_sentence_cap(m):
        word = m.group(1)
        if word in TECHNICAL_ACRONYMS_AND_PROPER_NOUNS or word.isupper() or len(word) == 1:
            return m.group(0)
        # A month that names a date keeps its capitalization ("my birthday is June 23rd").
        if word.lower() in _MONTH_NAMES and _MONTH_DAY_FOLLOW_REGEX.match(_next_token_after(text, m.end())):
            return m.group(0)

        # A weekday keeps its capitalization wherever it appears: English always
        # capitalizes them, and the ASR is the only source of that casing ("on
        # Tuesday, no, Wednesday" must not lose the capital on Wednesday).
        if word.lower() in _WEEKDAYS:
            return m.group(0)
        # Preserve plural acronyms mid-sentence ("LLMs", "VMs", "GPUs", "APIs", "SSDs"):
        # all-caps stem + trailing plural 's'. The base-length guard keeps "Is"/"As"/"Us"
        # from being exempted (they should still decapitalize to is/as/us).
        if len(word) > 2 and word.endswith("s") and word[:-1].isupper():
            return m.group(0)
        # Everything else: ASR can only add a capital it has a reason for, and
        # names, brands and products are exactly that. Lowercase only the words
        # known to be over-capitalised mid-sentence; a name it gets right stays
        # right ("I emailed Sarah", not "sarah").
        if word.lower() not in COMMON_MID_SENTENCE_WORDS:
            return m.group(0)
        lowercased = word[0].lower() + word[1:]
        return " " + lowercased

    return MID_SENTENCE_CAP_REGEX.sub(_replace_mid_sentence_cap, text)

# Subordinating conjunctions / relative pronouns following a period. "That" with
# a capital, or as "that's", starts a sentence of its own ("Okay, cool. That's
# good."), so only a bare lowercase "that" is a continuation.
SUBORD_CONJUNCTIONS_REGEX = re.compile(
    r"[.]\s+((?i:because|which|though|although)|that(?!['\u2019]))\b"
)

# Linking verbs followed by lowercase continuation
LINKING_VERB_LOWER_REGEX = re.compile(
    r"\b(is|are|was|were|am|be|been|being)\s*[.]\s+([a-z])"
)

# Lowercase continuation after a period
LOWERCASE_AFTER_PERIOD_REGEX = re.compile(
    r"[.]\s+([a-z])"
)

# Trailing muttered self-corrections (oops, whoops, nevermind) at end of dictation
# Standalone hesitation filler words (um, uh, er, ah)
FILLER_WORDS_REGEX = re.compile(
    r"\s*\b(?:um|uh|er|ah)\b\s*",
    re.IGNORECASE
)

# "where, uh, is it": the commas fence off the filler, and after a word that
# cannot end a clause neither belongs once it is gone. Elsewhere one is kept
# ("If it fails, uh, restart it"), so this list stays deliberately short.
FENCED_FILLER_REGEX = re.compile(
    r"(?<![\w'])(a|an|the|my|your|our|their|to|of|and|or|but|where),\s*(?:um|uh|er|ah),\s*",
    re.IGNORECASE
)

TRAILING_MUTTERINGS_REGEX = re.compile(
    r"([.?!,;:]|\s)\s*(?:oops|whoops|oopsy|whoopsy|oop|opps|nevermind|never\s+mind)[.!?,;:]*\s*$",
    re.IGNORECASE
)

STANDALONE_MUTTERINGS_REGEX = re.compile(
    r"^\s*(?:oops|whoops|oopsy|whoopsy|oop|opps|nevermind|never\s+mind)[.!?,;:]*\s*$",
    re.IGNORECASE
)

# ---------------------------------------------------------------------------
# Verbal self-corrections ("on Tuesday, no, Wednesday" -> "on Wednesday")
# ---------------------------------------------------------------------------
# Spoken retractions arrive in two shapes:
#
#   1. A phrase trigger: "X actually Y", "X no wait Y", "X I mean Y",
#      "X make that Y", "X or rather Y". Chained triggers collapse into one
#      retraction ("no wait make that Y"). "scratch that" / "strike that"
#      delete the preceding clause and supply no replacement, so they are
#      handled by their own pattern.
#   2. A bare "no": "X no Y" — the most common spoken form, and the one the
#      project's own demo exercises ("Tuesday, no, Wednesday").
#
# A trigger phrase alone does not justify a rewrite: "please make that happen"
# and "the deploy actually works" both contain one, and rewriting either
# destroys the sentence. A retraction is therefore only resolved when the
# retracted and replacement spans are the *same kind of value* — both weekdays,
# both clock times, both amounts. "I mean" is exempt from that check: it is
# never a verb phrase, and names ("send it to bob I mean alice") have no
# recognisable category.
_NUMBER_WORDS = frozenset((
    "zero one two three four five six seven eight nine ten eleven twelve "
    "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty "
    "thirty forty fifty sixty seventy eighty ninety hundred thousand million "
    "billion trillion dozen couple pair"
).split())
_ORDINAL_REGEX = re.compile(r"\d{1,2}(?:st|nd|rd|th)", re.IGNORECASE)
_CLOCK_REGEX = re.compile(
    r"\d{1,2}(?::\d{2})?\s*(?:am|pm)\b|\d{1,2}:\d{2}|noon|midnight|o'?clock",
    re.IGNORECASE,
)
_MONEY_REGEX = re.compile(
    r"^\s*(?:[$€£]\s*\d+(?:[.,]\d+)?"
    r"|\d+(?:[.,]\d+)?\s*(?:dollars?|bucks?|euros?|pounds?|cents?|percent|%))\s*$",
    re.IGNORECASE,
)
_RELATIVE_DAYS = ("today", "tomorrow", "tonight", "yesterday", "tonite")

#: Words that can never be a retracted or a replacement value. The pronouns and
#: determiners double as the span that must be *kept*: in "remind me tuesday no
#: wait make that wednesday", "me" belongs to the sentence, not to the date.
#: The trigger words themselves are here too, so a retracted span can never be
#: mistaken for the marker that follows it.
_RETRACTION_STOPWORDS = frozenset((
    "a an the this that these those it me my mine us our ours you your yours "
    "him his her hers them their theirs i we he she they "
    "and or but nor yet so then than as if because though although while "
    "is are was were am be been being do does did done have has had "
    "will would shall should can could might must "
    "to for at in on of with by from about into onto over under "
    "uh um er ah eh hmm erm uhh umm oh okay ok well just very really quite also too "
    "not actually mean rather make wait scratch strike "
    "sorry apologies apologise apologize apologizing apologising oops excuse bad"
).split())

#: End-of-phrase deletions: the marker stands alone and removes what precedes it.
_RETRACTION_DELETE_PHRASES = ("scratch that", "strike that", "never mind that", "never mind")
#: Markers that introduce a replacement value.
_RETRACTION_PHRASE_TRIGGERS = (
    "actually", "make that", "no wait", "i mean", "or rather",
    # An apology only ever *extends* a marker, but the cheap gate below has to let
    # the text through so the patterns can see it.
    "sorry", "apolog", "oops", "my bad", "excuse me",
)

_RETRACTION_TOKEN = r"[A-Za-z0-9$€£%.:'\-]+"
#: Whole words only, or "I meant" reads as "I mean" plus a stray "t".
_RETRACTION_TRIGGER_ALT = r"\b(?:actually|make\s+that|no\s+wait|I\s+mean|or\s+rather)\b"
#: An apology inside a correction ("Tuesday, no sorry, Wednesday") belongs to the
#: *marker*, never to the replacement value. It may extend a marker, but it never
#: starts one: "sorry" on its own is ordinary speech ("I'm sorry Wednesday works
#: for me"), and "Tuesday, sorry, Wednesday" needs punctuation to tell those two
#: apart, so it is deliberately left alone.
_RETRACTION_APOLOGY_ALT = (
    r"(?:i'?m\s+sorry|i\s+am\s+sorry|excuse\s+me|my\s+bad"
    r"|apolog(?:y|ies|ise|ize|ising|izing)|oops|sorry)"
)
#: Hesitation noise may sit between a marker and its value ("no uh Wednesday").
_RETRACTION_FILLER_ALT = r"\b(?:uh|um|er|ah|hmm|erm|uhh|umm)\b"
#: One or more chained markers, with apologies allowed anywhere after the first:
#: "no wait make that Wednesday" and "no sorry Wednesday" are both one retraction.
_RETRACTION_TRIGGER_CHAIN = (
    _RETRACTION_TRIGGER_ALT
    + r"(?:\s*,?\s*(?:" + _RETRACTION_TRIGGER_ALT + r"|" + _RETRACTION_APOLOGY_ALT + r"))*"
)
#: Optional hesitation noise before the replacement value.
_RETRACTION_FILLER_PREFIX = r"(?:" + _RETRACTION_FILLER_ALT + r"\s*,?\s*)*"
#: Sentence content that must survive a retraction ("remind **me** …").
_RETRACTION_KEEP = r"(?P<keep>(?:(?:me|us|you|him|her|them|it|the|my|your|our|their)\s+)*)"
_RETRACTION_PREP = r"(?:(?P<pre>\b(?:at|in|on|to|for|by|from|with|of|about)\s+))?"

# Verbal retractions and self-corrections (e.g. "5 PM... actually 6 PM",
# "John... I mean Alice", "on Tuesday... no wait Wednesday", "scratch that")
RETRACTION_REPLACEMENT_PATTERNS = [
    # "scratch that" / "strike that" / "never mind that" at end of phrase
    re.compile(r"(?:[,.]*\s*)(?:scratch\s+that|strike\s+that|never\s+mind\s+that)[.!?,;:]*\s*$", re.IGNORECASE),
    # "X... actually Y" / "X... make that Y" / "X... no wait Y" / "X... I mean Y"
    re.compile(
        _RETRACTION_KEEP + _RETRACTION_PREP
        + r"(?P<old>" + _RETRACTION_TOKEN + r"(?:\s+" + _RETRACTION_TOKEN + r")?)"
        + r"\s*[,.;:]*\s*"
        + r"(?P<trig>" + _RETRACTION_TRIGGER_CHAIN + r")"
        + r"\s*[,.;:]*\s*"
        + _RETRACTION_FILLER_PREFIX
        + r"(?P<new>" + _RETRACTION_TOKEN + r"(?:\s+" + _RETRACTION_TOKEN + r"){0,2})",
        re.IGNORECASE,
    ),
]
#: Bare "no" as a retraction marker ("on Tuesday, no, Wednesday"). It lives
#: outside RETRACTION_REPLACEMENT_PATTERNS because it *always* requires the
#: value-category guard below: the marker alone is never evidence enough.
_RETRACTION_BARE_NO_PATTERN = re.compile(
    _RETRACTION_KEEP + _RETRACTION_PREP
    + r"(?P<old>" + _RETRACTION_TOKEN + r"(?:\s+" + _RETRACTION_TOKEN + r")?)"
    + r"\s*[,.;:]*\s*\bno\b(?!\s+wait)\s*(?:,?\s*" + _RETRACTION_APOLOGY_ALT + r")?\s*[,.;:]*\s*"
    + _RETRACTION_FILLER_PREFIX
    + r"(?P<new>" + _RETRACTION_TOKEN + r"(?:\s+" + _RETRACTION_TOKEN + r"){0,2})",
    re.IGNORECASE,
)


#: Qualifiers that may precede a value in a retraction ("next Tuesday", "this Friday").
_VALUE_QUALIFIERS = frozenset(("next", "last", "this", "coming", "upcoming", "following"))
#: Words that belong to a clock time alongside the digits in it.
_CLOCK_WORDS = frozenset(("am", "pm", "a.m.", "p.m.", "noon", "midnight", "o'clock", "oclock", "hours", "hrs"))


def _value_category(span: str) -> str | None:
    """Classify a retracted/replacement span so like can replace like.

    Returns a category name (``weekday``, ``month``, ``relative_day``, ``time``,
    ``money``, ``ordinal``, ``number``, ``code``) or ``None`` when the span is
    not a recognisable value.

    **Every** token has to belong to the category. That strictness is the point:
    "sorry Wednesday" *contains* a weekday but is not a date, and accepting it as
    the replacement is how "Tuesday, no sorry, Wednesday" once came out as "sorry
    Wednesday".
    """
    low = span.strip().lower().rstrip(".,;:!?")
    if not low:
        return None
    tokens = [t.strip(".,;:!?") for t in low.split()]
    core = list(tokens)
    while core and core[0] in _VALUE_QUALIFIERS:
        core = core[1:]
    if not core:
        return None

    def _numeric(token: str) -> bool:
        return token.isdigit() or bool(_ORDINAL_REGEX.fullmatch(token))

    if any(t in _WEEKDAYS for t in core) and all(t in _WEEKDAYS or _numeric(t) for t in core):
        return "weekday"
    if any(t in _MONTH_NAMES for t in core) and all(t in _MONTH_NAMES or _numeric(t) for t in core):
        return "month"
    if all(t in _RELATIVE_DAYS for t in core):
        return "relative_day"
    if _CLOCK_REGEX.search(low) and all(_numeric(t) or t in _CLOCK_WORDS for t in core):
        return "time"
    if _MONEY_REGEX.match(low):
        return "money"
    if all(_ORDINAL_REGEX.fullmatch(t) for t in core):
        return "ordinal"
    if all(t in _NUMBER_WORDS or t.isdigit() for t in core):
        return "number"
    if len(core) == 1 and any(c.isdigit() for c in core[0]) and any(c.isalpha() for c in core[0]):
        return "code"
    return None


def _retraction_replacement(match, require_category: bool) -> str:
    """Rebuild a matched retraction, or hand the matched text back untouched."""
    keep = match.group("keep") or ""
    prep = match.group("pre") or ""
    old = match.group("old")
    raw_new = match.group("new")

    if any(t.strip(".,;:!?").lower() in _RETRACTION_STOPWORDS for t in old.split()):
        # The pattern consumed sentence content ("please make that happen"), not a
        # retracted value. Leave the text alone.
        return match.group(0)

    # The replacement ends at the first function word: "wednesday uh and uh also"
    # is just "wednesday" — the rest of the sentence follows the retraction.
    tokens = []
    for token in raw_new.split():
        if token.strip(".,;:!?").lower() in _RETRACTION_STOPWORDS:
            break
        tokens.append(token)
    if not tokens:
        return match.group(0)
    new = " ".join(tokens)

    if require_category:
        old_category = _value_category(old)
        if old_category is None or old_category != _value_category(new):
            return match.group(0)

    if prep and re.match(r"(?:at|in|on|to|for|by|from|with|of|about)\b", new, re.IGNORECASE):
        prep = ""
    return f"{keep}{prep}{new}"


def process_verbal_retractions(text: str, text_lower: str | None = None) -> str:
    """Resolve spoken self-corrections, replacing the retracted value in place.

    ``"on Tuesday, no, Wednesday"`` -> ``"on Wednesday"``,
    ``"at 5 PM... actually 6 PM"`` -> ``"at 6 PM"``,
    ``"send it to Bob... I mean Alice"`` -> ``"send it to Alice"``,
    ``"cancel the deploy, scratch that"`` -> ``"cancel the deploy"``.

    A rewrite needs a marker (a phrase trigger or a bare "no") *and*, for
    everything except "I mean", a retracted and a replacement value of the same
    kind. Anything ambiguous is returned unchanged.
    """
    if not text:
        return ""

    if text_lower is None:
        text_lower = text.lower()

    has_delete = any(p in text_lower for p in _RETRACTION_DELETE_PHRASES)
    has_trigger = any(p in text_lower for p in _RETRACTION_PHRASE_TRIGGERS)
    # "no" is common in ordinary speech ("no idea", "no problem"), so only pay for
    # the regex when the word is present at all.
    has_bare_no = "no" in text_lower and re.search(r"\bno\b(?!\s+wait)", text_lower) is not None
    if not (has_delete or has_trigger or has_bare_no):
        return text

    cleaned = text

    # 1. End-of-phrase deletions ("…, scratch that")
    if has_delete and RETRACTION_REPLACEMENT_PATTERNS[0].search(cleaned):
        cleaned = RETRACTION_REPLACEMENT_PATTERNS[0].sub("", cleaned)

    # 2. Phrase-triggered replacements ("X actually Y", "X no wait make that Y")
    if has_trigger and RETRACTION_REPLACEMENT_PATTERNS[1].search(cleaned):
        def _phrase_repl(m):
            trigger = m.group("trig").lower()
            if "i mean" not in trigger:
                return _retraction_replacement(m, require_category=True)
            # "I mean" needs no category because names have none ("to Bob I mean
            # Alice"), but the marker alone is ordinary English -- "you know what
            # I mean right" matched with old="know what" and new="right", which
            # stripped "know what" from the sentence. So require something that
            # actually says a retraction happened: a preposition, or values of
            # the same known kind on both sides.
            old_category = _value_category(m.group("old"))
            new_category = _value_category(m.group("new"))
            if not (
                m.group("pre")
                or (old_category is not None and old_category == new_category)
            ):
                return m.group(0)
            return _retraction_replacement(m, require_category=False)

        cleaned = RETRACTION_REPLACEMENT_PATTERNS[1].sub(_phrase_repl, cleaned)

    # 3. Bare "no" replacements, always category-guarded ("Tuesday, no, Wednesday")
    if has_bare_no and _RETRACTION_BARE_NO_PATTERN.search(cleaned):
        cleaned = _RETRACTION_BARE_NO_PATTERN.sub(
            lambda m: _retraction_replacement(m, require_category=True), cleaned
        )

    return cleaned.strip()


def _preserve_i_casing(char: str, text: str = "", pos: int = 0) -> str:
    """Preserves uppercase 'I' pronoun while lowercasing continuation words."""
    if not char:
        return ""
    if char.upper() == 'I':
        rest = text[pos:] if pos < len(text) else ""
        if not rest or rest[0] in " '.,!?;:\n\t":
            return 'I'
    return char.lower()


# ---------------------------------------------------------------------------
# Number words -> digits conversion
# ---------------------------------------------------------------------------
# Three conversion modes, selectable via VT_NUMBER_DIGITS or at runtime via
# set_number_digits_mode() (driven by the t2.NUMBER_MODE config setting and the
# TUI 'n' hotkey):
#   "auto"   (default): only collapse runs of 2+ consecutive spoken digits
#                       (phone numbers, serial numbers). Isolated number words
#                       in natural conversation stay spelled out.
#   "digits"          : convert every spoken number to digits, e.g.
#                       "six seven zero six seven zero six nine nine six" -> "7606706996"
#                       "twenty five" -> "25", "one hundred and fifty" -> "150"
#                       "twenty first" -> "21st", "fifth" -> "5th"
#                       "three point one four" -> "3.14"
#                       "fifty percent" -> "50%", "five pm" -> "5 PM"
#                       "nineteen eighty five" -> "1985"
#   "words"           : never convert (keep "one, two, three").
# VT_NUMBER_DIGITS env var accepts "1"/"true" (digits), "0"/"false" (words),
# or "auto"/"digits"/"words".

_NUMBER_ONES = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_NUMBER_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_NUMBER_SCALES = {
    "hundred": 100, "thousand": 1000, "million": 1_000_000,
    "billion": 1_000_000_000, "trillion": 1_000_000_000_000,
}
_ORDINAL_TO_CARDINAL = {
    "first": "one", "second": "two", "third": "three", "fourth": "four",
    "fifth": "five", "sixth": "six", "seventh": "seven", "eighth": "eight",
    "ninth": "nine", "tenth": "ten", "eleventh": "eleven", "twelfth": "twelve",
    "thirteenth": "thirteen", "fourteenth": "fourteen", "fifteenth": "fifteen",
    "sixteenth": "sixteen", "seventeenth": "seventeen", "eighteenth": "eighteen",
    "nineteenth": "nineteen", "twentieth": "twenty", "thirtieth": "thirty",
    "fortieth": "forty", "fiftieth": "fifty", "sixtieth": "sixty",
    "seventieth": "seventy", "eightieth": "eighty", "ninetieth": "ninety",
    "hundredth": "hundred", "thousandth": "thousand", "millionth": "million",
    "billionth": "billion",
}
_ORDINAL_VALUE = {k: i for i, k in enumerate(["first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth", "eleventh", "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth", "seventeenth", "eighteenth", "nineteenth"], start=1)}
_ORDINAL_VALUE.update({k: v for k, v in [("twentieth", 20), ("thirtieth", 30), ("fortieth", 40), ("fiftieth", 50), ("sixtieth", 60), ("seventieth", 70), ("eightieth", 80), ("ninetieth", 90), ("hundredth", 100), ("thousandth", 1000), ("millionth", 1_000_000), ("billionth", 1_000_000_000)]})

_DIGIT_WORDS = {
    "zero": "0", "oh": "0", "o": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
}
_DIGIT_WORD_ALT = "|".join(_DIGIT_WORDS)
_DIGIT_TOKEN = rf"(?:(?:double|triple)\s+)?(?:\b(?:{_DIGIT_WORD_ALT})\b|\d)"
# Two or more consecutive digit words / digits: "six seven zero" / "double oh seven" / "7 o 2" / "7 0 2"
_DIGIT_STRING_REGEX = re.compile(rf"\b(?:{_DIGIT_TOKEN})(?:\s+(?:{_DIGIT_TOKEN}))+\b", re.IGNORECASE)

#: A grouping of digits only collapses behind a phrase that says a number is
#: being read out. The grouping alone is not evidence: with no lead-in, "we need
#: 500 2000 more" matches the 3+4 form and comes out as "5002000".
_PHONE_LEAD_IN = (
    r"(?P<lead>\b(?:call|dial|dialing|dialling|phone|phoning|ring|ringing|text"
    r"|texting|mobile|cell|fax|whatsapp|number|extension|ext|reached)\s+"
    r"(?:(?:me|them|him|her|us|it)\s+)?(?:at\s+|is\s+)?)"
)
# Standard phone number groupings ("call 702 555 1234" -> "call 702-555-1234").
_PHONE_NUMBER_GROUP_10_11 = re.compile(
    _PHONE_LEAD_IN + r"(?:(?P<cc>1)[\s\-]+)?(?P<a>\d{3})[\s\-]+(?P<b>\d{3})[\s\-]+(?P<c>\d{4})\b"
)
# A phrase that can only mean a telephone, not a bare "number" or "reached".
_TELEPHONE_LEAD_IN = (
    r"(?P<lead>\b(?i:(?:phone|cell|mobile|telephone)\s+number(?:\s+is)?"
    r"|(?:my|his|her|their)\s+number\s+is"
    r"|(?:call|text|dial)(?:\s+(?:me|them|him|her|us))?(?:\s+at)?))\s*"
)
# ASR may put commas or stops between the groups, glue the first group to the
# word before it ("number702, 555, 1234") or run all ten digits together. Lists,
# order and account numbers look the same, so this needs a telephone phrase and
# area and exchange codes that do not start with 0 or 1.
_PHONE_SEP = r"(?:\s*[,.\-]\s*|\s+)?"
_PHONE_NUMBER_TELEPHONE = re.compile(
    _TELEPHONE_LEAD_IN
    + rf"(?:(?P<cc>1){_PHONE_SEP})?(?P<a>[2-9]\d{{2}}){_PHONE_SEP}(?P<b>[2-9]\d{{2}}){_PHONE_SEP}(?P<c>\d{{4}})\b"
)
_PHONE_NUMBER_GROUP_7 = re.compile(
    _PHONE_LEAD_IN + r"(?P<a>\d{3})\s+(?P<b>\d{4})\b"
)

# Cheap single-scan gate: several passes only matter when digits exist at all.
_ANY_DIGIT_REGEX = re.compile(r"\d")

def _format_phone_10_11(m: re.Match) -> str:
    cc = f"{m.group('cc')}-" if m.group("cc") else ""
    return f"{m.group('lead').rstrip()} {cc}{m.group('a')}-{m.group('b')}-{m.group('c')}"

def _collapse_phone_7(m: re.Match) -> str:
    return f"{m.group('lead')}{m.group('a')}{m.group('b')}"

def _format_phone_numbers(text: str) -> str:
    text = _PHONE_NUMBER_GROUP_10_11.sub(_format_phone_10_11, text)
    text = _PHONE_NUMBER_TELEPHONE.sub(_format_phone_10_11, text)
    return _PHONE_NUMBER_GROUP_7.sub(_collapse_phone_7, text)

class _TrieNode:
    __slots__ = ("children", "is_end")
    def __init__(self):
        self.children = {}
        self.is_end = False

def _build_trie_regex(words: list[str]) -> str:
    """Builds a compact nested alternation regex from a list of words/phrases."""
    root = _TrieNode()
    for w in words:
        curr = root
        for char in w:
            curr = curr.children.setdefault(char, _TrieNode())
        curr.is_end = True

    def _node_to_regex(node: _TrieNode) -> str:
        if not node.children:
            return ""
        alts = []
        for char, child in sorted(node.children.items()):
            sub = _node_to_regex(child)
            esc = re.escape(char)
            if child.is_end and sub:
                alts.append(f"{esc}(?:{sub})?")
            elif child.is_end:
                alts.append(esc)
            else:
                alts.append(f"{esc}{sub}")
        if len(alts) == 1:
            return alts[0]
        return "(?:" + "|".join(alts) + ")"

    return _node_to_regex(root)

_NUMBER_WORD_LIST = [
    "zero", "oh", "o", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
    "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty", "thirty",
    "forty", "fifty", "sixty", "seventy", "eighty", "ninety", "hundred", "thousand", "million", "billion",
    "trillion", "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth",
    "eleventh", "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth", "seventeenth",
    "eighteenth", "nineteen", "twentieth", "thirtieth", "fortieth", "fiftieth", "sixtieth",
    "seventieth", "eightieth", "ninetieth", "hundredth", "thousandth", "millionth", "billionth",
    "point", "percent", "o'clock", "am", "pm", "a.m.", "p.m.", "a m", "p m", "double", "triple"
]
_NUMBER_WORD = _build_trie_regex(sorted(_NUMBER_WORD_LIST, key=len, reverse=True))
_NUMBER_PHRASE_REGEX = re.compile(
    r"\b(?:a\s+)?(?:" + _NUMBER_WORD + r")(?:(?:[\s\-]+|\s+and\s+)(?:" + _NUMBER_WORD + r"))*\b",
    re.IGNORECASE,
)

_ALL_NUMBER_WORDS_SET = frozenset(
    list(_NUMBER_ONES.keys()) +
    list(_NUMBER_TENS.keys()) +
    list(_NUMBER_SCALES.keys()) +
    list(_ORDINAL_TO_CARDINAL.keys()) +
    ["oh", "o", "point", "percent", "o'clock", "am", "pm", "double", "triple", "a.m.", "p.m."]
)

# Contexts where a standalone "one" is a pronoun/idiom, not a number
_ONE_BEFORE_PROTECT = {"the", "this", "that", "no", "any", "each", "every", "first", "last",
                       "only", "another", "other", "some", "big", "little", "small", "number"}
_ONE_AFTER_PROTECT = {"of", "thing", "more", "way", "day", "time", "side", "another", "hand",
                      "eye", "ear", "one"}


def _ordinal_suffix(n: int) -> str:
    if 10 <= n % 100 <= 20:
        return "th"
    return {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")


def _parse_cardinal(tokens):
    """Parse a list of cardinal word tokens into an int, or None if invalid.
    Rejects invalid orderings (e.g. 'nine thirty' is a clock time, not a cardinal)."""
    if not tokens:
        return None
    total = 0
    current = 0
    last_was_ones = False
    for tok in tokens:
        if tok == "and":
            last_was_ones = False
            continue
        v_one = _NUMBER_ONES.get(tok)
        if v_one is not None:
            if last_was_ones:
                return None  # 'one two' style digit string, not a cardinal
            current += v_one
            last_was_ones = True
            continue
        v_ten = _NUMBER_TENS.get(tok)
        if v_ten is not None:
            if last_was_ones:
                return None  # 'nine thirty' is not a valid cardinal
            current += v_ten
            last_was_ones = False
            continue
        v_scale = _NUMBER_SCALES.get(tok)
        if v_scale is not None:
            if v_scale >= 1000:
                total += (current or 1) * v_scale
                current = 0
            else:
                current = (current or 1) * v_scale
            last_was_ones = False
            continue
        return None
    return total + current


def _parse_ordinal(tokens):
    """
    Parse an ordinal phrase: 'fifth' -> (5, 'th'); 'twenty first' -> (21, 'st');
    'one hundred and fifth' -> (105, 'th'). Returns (number, suffix) or None.
    The tokens before the final ordinal must form a valid tens/scale construction
    (e.g. 'twenty first', 'one hundred and first') so 'one second' stays as-is.
    """
    if not tokens:
        return None
    last = tokens[-1].lower()
    v_ord = _ORDINAL_VALUE.get(last)
    if v_ord is None:
        return None
    card_tokens = []
    for i, tok in enumerate(tokens):
        tl = tok.lower()
        if i == len(tokens) - 1:
            card_tokens.append(_ORDINAL_TO_CARDINAL[tl])
        elif tl == "and":
            card_tokens.append(tl)
        elif tl in _NUMBER_TENS or tl in _NUMBER_SCALES:
            card_tokens.append(tl)
        elif tl in _NUMBER_ONES and i + 1 < len(tokens) and tokens[i + 1].lower() in _NUMBER_SCALES:
            # "one" allowed only when building a scale like "one hundred"
            card_tokens.append(tl)
        else:
            return None
    n = _parse_cardinal(card_tokens)
    if n is None:
        return None
    return n, _ordinal_suffix(v_ord)


_YEAR_REGEX_1 = re.compile(
    r"^(nineteen|twenty)\s+(ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|"
    r"eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)"
    r"(?:\s+(one|two|three|four|five|six|seven|eight|nine))?$"
)
_YEAR_REGEX_2 = re.compile(r"^two\s+thousand(?:\s+and)?(?:\s+(.+))?$")

def _parse_year(phrase_lower: str):
    """Recognize common spoken-year patterns, e.g. 'nineteen eighty five' -> 1985."""
    if not (phrase_lower.startswith("nineteen ") or phrase_lower.startswith("twenty ") or phrase_lower.startswith("two thousand")):
        return None
    m = _YEAR_REGEX_1.match(phrase_lower)
    if m:
        century = 1900 if m.group(1) == "nineteen" else 2000
        rest = _NUMBER_TENS.get(m.group(2), 0) or _NUMBER_ONES.get(m.group(2), 0)
        if m.group(3):
            rest += _NUMBER_ONES[m.group(3)]
        return century + rest
    m2 = _YEAR_REGEX_2.match(phrase_lower)
    if m2:
        if not m2.group(1):
            return 2000
        n = _parse_cardinal(m2.group(1).split())
        if n is not None and n < 100:
            return 2000 + n
    return None


def _expand_digit_string(m):
    """Convert a matched digit-word string (e.g. 'double oh seven', '7 o 2') into digits.

    Two guards keep natural speech out of the digit path:

    * A run that ends in ``one`` followed by a pronoun context is not a digit
      string at all: "oh one of them" / "oh one of those" / "one thing".
    * A two-token run that *starts* with the interjection "oh"/"o" and
      continues into prose is read as an interjection, not a leading zero:
      "oh five of them" stays words. Real chains that begin with "oh"
      (phone numbers like "oh five five five one two three four") are longer,
      and a standalone "oh seven" at the end of an utterance still makes "07".
    """
    parts = m.group(0).replace("-", " ").split()
    lowered = [p.lower() for p in parts]

    # Guard 1: trailing "one" acting as a pronoun ("one of them", "one of those").
    if lowered[-1] == "one":
        nxt = re.match(r"\s*([A-Za-z]+)", m.string[m.end():])
        if nxt and nxt.group(1).lower() in _ONE_AFTER_PROTECT:
            return m.group(0)

    # Guard 2: leading "oh"/"o" + a single digit token, followed by more prose.
    if len(lowered) == 2 and lowered[0] in ("oh", "o"):
        if re.match(r"\s*[A-Za-z0-9]", m.string[m.end():]):
            return m.group(0)

    out = []
    i = 0
    while i < len(parts):
        p = parts[i].lower()
        if p in ("double", "triple"):
            mult = 2 if p == "double" else 3
            i += 1
            if i < len(parts):
                next_p = parts[i].lower()
                val = next_p if next_p.isdigit() else _DIGIT_WORDS.get(next_p, "")
                out.append(val * mult)
        else:
            if p.isdigit():
                out.append(p)
            else:
                out.append(_DIGIT_WORDS.get(p, ""))
        i += 1
    return "".join(out)


def _is_pure_digit_string(tokens):
    """True if every token is a digit word (or 'double X'/'triple X' or literal digit)."""
    i = 0
    while i < len(tokens):
        t = tokens[i].lower()
        if t in ("double", "triple"):
            if i + 1 < len(tokens) and (tokens[i + 1].lower() in _DIGIT_WORDS or tokens[i + 1].isdigit()):
                i += 2
                continue
            return False
        if t in _DIGIT_WORDS or t.isdigit():
            i += 1
            continue
        return False
    return True


def _parse_clock_time(body):
    """Parse 'nine thirty' / 'three fifteen' / 'one oh five' / 'two' as clock time
    -> '9:30' / '3:15' / '1:05' / '2'."""
    parts = body.split()
    lp = len(parts)
    if lp == 1:
        h = _NUMBER_ONES.get(parts[0])
        if h is not None and 1 <= h <= 12:
            return str(h)
    elif lp == 2:
        h = _NUMBER_ONES.get(parts[0])
        m1 = _NUMBER_ONES.get(parts[1])  # teens: 10-19
        m2 = _NUMBER_TENS.get(parts[1])  # tens: 20-59
        if h is not None and 1 <= h <= 12:
            if m1 is not None and 10 <= m1 < 20:
                return f"{h}:{m1}"
            if m2 is not None and m2 >= 20:
                return f"{h}:{m2}"
    elif lp == 3:
        h = _NUMBER_ONES.get(parts[0])
        m2 = _NUMBER_TENS.get(parts[1])
        o = _NUMBER_ONES.get(parts[2])
        if h is not None and 1 <= h <= 12 and m2 is not None and o is not None:
            return f"{h}:{m2 + o:02d}"
        # "one oh five" -> 1:05 (the spoken zero before single-digit minutes)
        if h is not None and 1 <= h <= 12 and parts[1] in ("oh", "o", "zero") \
                and o is not None and o < 10:
            return f"{h}:{o:02d}"
    return None


#: A neighbour word is the only evidence allowed to pick a reading: "one forty
#: nine" on its own is genuinely 1:49, $1.49 or 149, so it is never guessed.
_CLOCK_TRIGGER_WORDS = frozenset(("at", "around", "until", "till", "til"))
_MONEY_WORDS = frozenset(("dollars", "dollar", "bucks", "buck", "usd"))


def _triggered_clock(body, before, after):
    """Clock reading of a spoken number, if a neighbour word asks for one.

    "at one forty nine" -> '1:49'; "one forty nine dollars" -> '1.49' (the
    currency pass below turns that into '$1.49'). One parse, two separators.
    """
    clock = _parse_clock_time(_normalize_a_an(body))
    if clock is None:
        return None
    if before in _CLOCK_TRIGGER_WORDS:
        return clock
    if after in _MONEY_WORDS:
        return clock.replace(":", ".")
    return None


#: "$1.49" / "$25.50" / "$350" from what the number pass produced. Fractions
#: first, because "25 dollars 50" must not be read as a whole number of dollars.
_MONEY_FRACTION = re.compile(r"(?<![\w$])(\d{1,3})\s+dollars?\s+(\d{1,2})(?!\d)", re.I)
_MONEY_DOLLAR_CENTS = re.compile(
    r"(?<![\w$])(?:a|one)\s+dollars?\s+(\d{1,2})(?!\d)", re.I)
_MONEY_WHOLE = re.compile(
    r"(?<![\w$])(\d{1,3}(?:\.\d{1,2})?)\s+(?:dollars?|bucks?|usd)(?!\w)", re.I)


def _convert_currency(text):
    """'25 dollars' -> '$25', 'a dollar 49' -> '$1.49', '25 dollars 50' -> '$25.50'."""
    text = _MONEY_FRACTION.sub(lambda m: f"${m.group(1)}.{int(m.group(2)):02d}", text)
    text = _MONEY_DOLLAR_CENTS.sub(
        lambda m: f"$1.{int(m.group(1)):02d}", text)
    return _MONEY_WHOLE.sub(lambda m: f"${m.group(1)}", text)


def _normalize_a_an(phrase):
    """Replace a leading 'a'/'an' before a number word with 'one' (e.g. 'a hundred' -> 'one hundred')."""
    parts = phrase.split()
    if parts and parts[0] in ("a", "an") and len(parts) > 1:
        parts[0] = "one"
    return " ".join(parts)


_TIME_MARKERS = (("o'clock", "o'clock"), ("p.m.", "PM"), ("a.m.", "AM"), ("p m", "PM"), ("a m", "AM"), ("pm", "PM"), ("am", "AM"))
_TIME_MARKERS_TUPLE = ("o'clock", "p.m.", "a.m.", "p m", "a m", "pm", "am")

def _convert_number_phrase(m):
    """Try to convert a number-word phrase to digits; return unchanged if unparseable."""
    phrase = m.group(0).strip()
    tokens = phrase.replace("-", " ").split()
    lower_tokens = [t.lower() for t in tokens]
    joined = " ".join(lower_tokens)

    # Protect ambiguous standalone "one" ("the one", "no one", "one of", "one thing"...)
    before = m.string[:m.start()].rstrip().rsplit(None, 1)[-1].lower() if m.start() > 0 else ""
    after = m.string[m.end():].lstrip().split(None, 1)[0].lower() if m.end() < len(m.string) else ""
    if len(lower_tokens) == 1 and lower_tokens[0] == "one":
        if (
            before in _ONE_BEFORE_PROTECT
            or before in _ORDINAL_TO_CARDINAL
            or bool(re.fullmatch(r"\d+(?:st|nd|rd|th)", before))
            or after in _ONE_AFTER_PROTECT
        ):
            return m.group(0)
        return "1"

    # Protect ambiguous standalone "o" or "oh" ("the letter O", "O Canada", "O Lord"...)
    if len(lower_tokens) == 1 and lower_tokens[0] in ("o", "oh"):
        return m.group(0)

    # A stated neighbour word picks the clock/money reading of a spoken time
    # ("at one forty nine" -> 1:49, "one forty nine dollars" -> 1.49). Before
    # the digit-string collapse, which would make "one oh five" into 105.
    if len(lower_tokens) > 1:
        triggered = _triggered_clock(joined, before, after)
        if triggered is not None:
            return triggered

    # Digit strings / phone numbers (2+ consecutive digit words): "six seven zero" -> "670"
    if len(lower_tokens) >= 2 and _is_pure_digit_string(lower_tokens):
        return _expand_digit_string(m)

    # Percent: "fifty percent" -> "50%"
    if joined.endswith("percent"):
        body = joined[: -len("percent")].strip()
        if body:
            n = _parse_cardinal(_normalize_a_an(body).split())
            if n is not None:
                return f"{n}%"

    # Time: "five pm" / "five p m" / "five p.m." / "five o'clock" -> "5 PM" / "5 o'clock"
    if joined.endswith(_TIME_MARKERS_TUPLE):
        for marker, repl in _TIME_MARKERS:
            if joined.endswith(marker):
                body = joined[: -len(marker)].strip()
                if body:
                    n = _parse_cardinal(_normalize_a_an(body).split())
                    if n is not None:
                        return f"{n} {repl}"
                    clock = _parse_clock_time(_normalize_a_an(body))
                    if clock is not None:
                        return f"{clock} {repl}"
                break

    # Decimal: "three point one four" -> "3.14"
    if " point " in joined:
        left, _, right = joined.partition(" point ")
        n = _parse_cardinal(_normalize_a_an(left).split())
        if n is not None and right:
            frac = []
            ok = True
            for w in right.split():
                if w in _DIGIT_WORDS:
                    frac.append(_DIGIT_WORDS[w])
                elif w in _NUMBER_TENS or w in _NUMBER_ONES:
                    frac.append(str(_parse_cardinal([w])))
                else:
                    ok = False
                    break
            if ok and frac:
                return f"{n}.{''.join(frac)}"

    # Years
    if joined.startswith(("nineteen ", "twenty ", "two thousand")):
        y = _parse_year(joined)
        if y is not None:
            return str(y)

    # Ordinals
    ord_ = _parse_ordinal(tokens)
    if ord_ is not None:
        n, suffix = ord_
        return f"{n}{suffix}"

    # Cardinals
    if lower_tokens[0] in ("a", "an") and len(lower_tokens) > 1:
        card_tokens = ["one"] + lower_tokens[1:]
    else:
        card_tokens = lower_tokens

    n = _parse_cardinal(card_tokens)
    if n is not None:
        return f"{n:,}" if n >= 1000 else str(n)

    return m.group(0)


def _has_number_words(text_lower: str) -> bool:
    for word in text_lower.split():
        w = word.strip(".,!?:;\"'()[]{}")
        if w in _ALL_NUMBER_WORDS_SET:
            return True
        if "-" in w:
            for part in w.split("-"):
                if part in _ALL_NUMBER_WORDS_SET:
                    return True
    return False


NUMBER_MODES = ("auto", "digits", "words")

# Canonical runtime mode. "auto" is the smart default: only consecutive digit
# runs (phone/serial numbers) are collapsed, isolated numbers stay as words.
_number_digits_mode = "auto"


def normalize_number_mode(value) -> str:
    """Coerce a bool / "1"/"0" / mode string into a canonical number mode.

    Backwards compatibility: ``True`` (or ``"1"``) means full conversion
    (``"digits"``) and ``False`` (or ``"0"``) means ``"words"``. Unknown values
    fall back to the smart ``"auto"`` mode.
    """
    if isinstance(value, bool):
        return "digits" if value else "words"
    if isinstance(value, (int, float)):
        return "digits" if value else "words"
    if value is None:
        return "auto"
    mode = str(value).strip().lower()
    if mode in ("auto", "smart", "consecutive", "consecutive_numbers"):
        return "auto"
    if mode in ("digits", "digit", "numeric", "numbers", "number", "1", "true", "yes", "on"):
        return "digits"
    if mode in ("words", "word", "spelled", "spelled_out", "spell", "0", "false", "no", "off"):
        return "words"
    return "auto"


def _effective_number_mode() -> str:
    """Resolve the active mode, honoring an explicit VT_NUMBER_DIGITS override."""
    env = os.environ.get("VT_NUMBER_DIGITS")
    if env is not None and env.strip() != "":
        return normalize_number_mode(env)
    return _number_digits_mode


def get_number_digits_mode() -> str:
    """Return the active number conversion mode ("auto" / "digits" / "words")."""
    return _number_digits_mode


def set_number_digits_mode(mode) -> None:
    """Set the runtime number conversion mode (used by the 'n' hotkey)."""
    global _number_digits_mode
    _number_digits_mode = normalize_number_mode(mode)
    if "VT_NUMBER_DIGITS" in os.environ:
        os.environ["VT_NUMBER_DIGITS"] = _number_digits_mode


def is_number_digits_enabled() -> bool:
    """True when any conversion is active (i.e. mode is not "words")."""
    return _number_digits_mode != "words"


def set_number_digits_enabled(enabled) -> None:
    """Backwards-compatible toggle: True -> "digits", False -> "words".

    Also accepts the canonical mode strings ("auto"/"digits"/"words").
    """
    set_number_digits_mode(enabled)


def convert_number_words_to_digits(text: str, text_lower: str | None = None, mode: str | None = None) -> str:
    """Convert spoken number words in text to digits according to the active mode.

    - ``"words"``: return text unchanged.
    - ``"auto"``: collapse only runs of 2+ consecutive digit words
      ("five five five one two one two" -> "5551212"); isolated numbers such as
      "bring one of them over here" / "I have two dogs" stay spelled out.
    - ``"digits"``: full conversion of cardinals, ordinals, years, decimals,
      percents, times and digit strings.

    ``mode`` may be supplied by a caller that already resolved it (avoids a
    second environment lookup per utterance).
    """
    if mode is None:
        mode = _effective_number_mode()
    if mode == "words":
        return text
    if not text:
        return ""

    if mode == "auto":
        # Smart mode: only consecutive spoken digits (phone/serial numbers).
        if _DIGIT_STRING_REGEX.search(text):
            text = _DIGIT_STRING_REGEX.sub(_expand_digit_string, text)
        # Grouped literal digits ("702 555 1234") only exist when digits are present.
        if _ANY_DIGIT_REGEX.search(text):
            text = _format_phone_numbers(text)
        return text

    if text_lower is None:
        text_lower = text.lower()
    if not _has_number_words(text_lower):
        if _ANY_DIGIT_REGEX.search(text):
            text = _format_phone_numbers(text)
        return text
    converted = _NUMBER_PHRASE_REGEX.sub(_convert_number_phrase, text)
    converted = _convert_currency(converted)
    if _DIGIT_STRING_REGEX.search(converted):
        converted = _DIGIT_STRING_REGEX.sub(_expand_digit_string, converted)
    if _ANY_DIGIT_REGEX.search(converted):
        converted = _format_phone_numbers(converted)
    return converted


# ---------------------------------------------------------------------------
# Digits -> Words (ordinals + small standalone cardinals)
# ---------------------------------------------------------------------------
# In "auto" (default) and "words" modes, isolated numerals that ASR emits as
# digits are read back as words, matching how people actually speak:
#   "the 5th item"      -> "the fifth item"
#   "I have 2 dogs"     -> "I have two dogs"
#   "there are 12 left" -> "there are twelve left"
# Digit *chains* (phone/serial numbers) are collapsed earlier and are never
# expanded, so "7025551234" survives untouched. "digits" mode is a hard opt-out.
_ONES_WORD = (
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
    "seventeen", "eighteen", "nineteen",
)
_TENS_WORD = {
    20: "twenty", 30: "thirty", 40: "forty", 50: "fifty",
    60: "sixty", 70: "seventy", 80: "eighty", 90: "ninety",
}
_SCALE_WORDS = (
    (1_000_000_000_000, "trillion"), (1_000_000_000, "billion"),
    (1_000_000, "million"), (1_000, "thousand"),
)
_LAST_WORD_ORDINAL = {
    "zero": "zeroth", "one": "first", "two": "second", "three": "third",
    "four": "fourth", "five": "fifth", "six": "sixth", "seven": "seventh",
    "eight": "eighth", "nine": "ninth", "ten": "tenth", "eleven": "eleventh",
    "twelve": "twelfth", "thirteen": "thirteenth", "fourteen": "fourteenth",
    "fifteen": "fifteenth", "sixteen": "sixteenth", "seventeen": "seventeenth",
    "eighteen": "eighteenth", "nineteen": "nineteenth", "twenty": "twentieth",
    "thirty": "thirtieth", "forty": "fortieth", "fifty": "fiftieth",
    "sixty": "sixtieth", "seventy": "seventieth", "eighty": "eightieth",
    "ninety": "ninetieth", "hundred": "hundredth", "thousand": "thousandth",
    "million": "millionth", "billion": "billionth", "trillion": "trillionth",
}

# Ordinal written as digits (1st / 2nd / 23rd / 100th).
_ORDINAL_DIGIT_REGEX = re.compile(r"\b(\d{1,12})(?:st|nd|rd|th)\b", re.IGNORECASE)

# "small" = 0-20; larger isolated numerals (years, versions, quantities) stay digits.
_SMALL_CARDINAL_MAX = 20
_STANDALONE_CARDINAL_REGEX = re.compile(
    r"(?<![\d.,:/\-#$€£])\b(\d{1,2})\b(?!\.\d)(?!:\d)(?!/\d)(?!-\d)(?!,\d)"
)

# Preceding words that mean the digits are an identifier, not a count.
_CARDINAL_BEFORE_GUARD = frozenset({
    # "dot"/"slash" keep spoken IP and CIDR digits intact for the path pass,
    # which runs later and needs them as digits: "10 dot 0 dot 0 dot 0 slash 24".
    "dot", "slash",
    "version", "ver", "v", "ios", "iphone", "ipad", "ipod", "android", "windows",
    "macos", "covid", "sars", "h264", "h265", "mp3", "mp4",
    "chapter", "ch", "page", "pg", "section", "sec", "figure", "fig", "table",
    "route", "rt", "highway", "hwy", "interstate", "exit", "gate", "room", "suite",
    "floor", "level", "stage", "phase", "step", "model", "part", "code", "item",
    "order", "invoice", "ticket", "port", "pin", "line", "no", "number", "unit",
    "apt", "zip", "area", "dial", "ext", "episode", "season", "track", "disk",
    "volume", "vol", "act", "scene", "grade", "rank", "slot", "bay", "berth",
    "flight", "train", "bus", "terminal", "lane", "apartment", "building", "block",
    "lot", "ps", "xbox", "series", "gen", "mark", "type", "class", "category",
    "tier", "round", "week", "sensor", "bank", "account", "speed",
    "usb", "hdmi", "pcie", "sata", "nvme", "displayport", "thunderbolt", "ethernet",
    "pixel", "megapixel", "protocol", "frame", "wave", "layer", "draft",
})

# Following tokens where digits are conventional (times, units, symbols).
_CARDINAL_AFTER_GUARD = frozenset({
    # "dot" marks a spoken IP: the digits before it must stay digits.
    "dot",
    "pm", "am", "a.m.", "p.m.", "percent", "%", "°", "o'clock", "oclock",
    "kg", "km", "cm", "mm", "lbs", "lb", "oz", "gb", "mb", "kb", "tb",
    "ms", "ft", "fahrenheit", "celsius", "kelvin",
    # The same measurements spoken in full ("7 centimeters" like "7 cm").
    "millimeter", "millimeters", "centimeter", "centimeters", "meter", "meters",
    "kilometer", "kilometers", "millimetre", "millimetres", "centimetre",
    "centimetres", "metre", "metres", "kilometre", "kilometres",
    "inch", "inches", "gram", "grams", "kilogram", "kilograms", "milliliter",
    "milliliters", "millilitre", "millilitres", "liter", "liters", "litre",
    "litres", "gigabyte", "gigabytes", "megabyte", "megabytes", "terabyte",
    "terabytes", "millisecond", "milliseconds", "degree", "degrees",
})


def _int_to_cardinal_words(n: int):
    """Render an integer 0..999,999,999,999 as English words (None if out of range)."""
    if n < 0:
        return None
    if n < 20:
        return _ONES_WORD[n]
    if n < 100:
        tens, rest = divmod(n, 10)
        return _TENS_WORD[tens * 10] + (f" {_ONES_WORD[rest]}" if rest else "")
    if n < 1000:
        hundreds, rest = divmod(n, 100)
        return _ONES_WORD[hundreds] + " hundred" + (f" {_int_to_cardinal_words(rest)}" if rest else "")
    for scale, name in _SCALE_WORDS:
        if n >= scale:
            head_n, rest = divmod(n, scale)
            head = _int_to_cardinal_words(head_n)
            if head is None:
                return None
            return head + f" {name}" + (f" {_int_to_cardinal_words(rest)}" if rest else "")
    return None


def _int_to_ordinal_words(n: int):
    """Render an integer as an English ordinal (1 -> 'first', 23 -> 'twenty third')."""
    cardinal = _int_to_cardinal_words(n)
    if cardinal is None:
        return None
    head, sep, last = cardinal.rpartition(" ")
    ordinal_last = _LAST_WORD_ORDINAL.get(last)
    if ordinal_last is None:
        return None
    return f"{head}{sep}{ordinal_last}"


def _prev_word_before(text: str, pos: int) -> str:
    before = text[:pos].rstrip()
    m = re.search(r"([\w#]+)$", before)
    return m.group(1).lower() if m else ""


def _next_token_after(text: str, pos: int) -> str:
    m = re.match(r"\s*([%$€£°]|\w+)", text[pos:])
    return m.group(1).lower() if m else ""


def _ordinal_digit_repl(m: re.Match) -> str:
    words = _int_to_ordinal_words(int(m.group(1)))
    return words if words else m.group(0)


def _small_cardinal_repl(m: re.Match) -> str:
    n = int(m.group(1))
    if n > _SMALL_CARDINAL_MAX:
        return m.group(0)
    # Leading zeros mean a code/number, not a count: "07", "01", "007".
    raw = m.group(1)
    if len(raw) > 1 and raw[0] == "0":
        return m.group(0)
    if _prev_word_before(m.string, m.start()) in _CARDINAL_BEFORE_GUARD:
        return m.group(0)
    if _next_token_after(m.string, m.end()) in _CARDINAL_AFTER_GUARD:
        return m.group(0)
    words = _int_to_cardinal_words(n)
    return words if words else m.group(0)


def expand_digits_to_words(text: str, mode: str | None = None) -> str:
    """Spell out ordinal digits and small standalone cardinals.

    Active in ``auto`` (default) and ``words`` modes; a no-op in ``digits`` mode.
    Digit chains (phone/serial numbers) are collapsed before this runs and are
    never expanded.
    """
    if not text:
        return text
    if (mode or _effective_number_mode()) == "digits":
        return text
    # Both passes below require digits; skip two regex scans on digit-free prose.
    if not _ANY_DIGIT_REGEX.search(text):
        return text
    if _ORDINAL_DIGIT_REGEX.search(text):
        text = _ORDINAL_DIGIT_REGEX.sub(_ordinal_digit_repl, text)
    if _STANDALONE_CARDINAL_REGEX.search(text):
        text = _STANDALONE_CARDINAL_REGEX.sub(_small_cardinal_repl, text)
    return text


# ---------------------------------------------------------------------------
# Spoken-date formatting
# ---------------------------------------------------------------------------
# Dates are the one place a day is always written as an ordinal numeral, even in
# the default "auto" mode where a bare ordinal normally reads as words
# ("the 5th item" -> "the fifth item"). This runs *after*
# expand_digits_to_words(), so "October twentieth" and "October 20th" converge on
# the same canonical output:
#   "October twentieth"                    -> "October 20th"
#   "October the twentieth"                -> "October 20th"
#   "October twenty"                       -> "October 20th"
#   "the twentieth of October"             -> "the 20th of October"
#   "October twentieth twenty twenty five" -> "October 20th, 2025"
#   "October twenty twenty five"           -> "October 2025"
# "words" mode stays spelled out by design; "digits" mode already produces the
# numeral form and this pass is idempotent on it.
_MONTH_ALT = "|".join(_MONTH_NAMES)

# "March" and "May" are ordinary English verbs, so a bare cardinal after them is
# only read as a day when the month is unambiguously a date: it is capitalized,
# or it follows a date lead-in. Guards against "you may first ask" and
# "we march twenty miles".
_AMBIGUOUS_MONTHS = frozenset({"march", "may"})
_DATE_LEAD_WORDS = frozenset({
    "on", "in", "by", "till", "until", "before", "after", "since", "from",
    "of", "the", "for", "at", "this", "next", "last", "around", "during",
})

# A cardinal day is accepted only when it terminates the date phrase (a year,
# punctuation, end of text, or a clause leader such as a copula or pronoun).
# "in October twenty people came" therefore stays prose, not "October 20th people".
_DATE_TAIL_WORDS = frozenset({
    "is", "was", "are", "were", "will", "would", "and", "or", "but", "so",
    "i", "we", "you", "they", "he", "she", "it", "there", "this", "that",
    "the", "a", "an", "my", "our", "your", "his", "her", "their",
    "at", "in", "on", "by", "for", "to", "with", "from", "until", "till",
    "before", "after", "since", "as", "when", "if", "which", "who",
})

_NUM_WORD_RUN = rf"(?:{_NUMBER_WORD})(?:(?:[\s-]+|\s+and\s+)(?:{_NUMBER_WORD}))*"
_DIGIT_RUN = r"\d{1,4}(?:st|nd|rd|th)?(?!\d)"
_DAY_TAIL = rf"(?:{_NUM_WORD_RUN}|{_DIGIT_RUN})"
_YEAR_TAIL = (
    rf"(?:\d{{4}}(?!\d)|(?:nineteen|twenty|two\s+thousand)"
    rf"(?:(?:[\s-]+|\s+and\s+)(?:{_NUMBER_WORD}))*)"
)
_DAY_DIGIT_SPLIT = re.compile(r"^(\d+)(st|nd|rd|th)?$", re.IGNORECASE)

# "the fourth of July" (day before the month)
_DATE_OF_MONTH_REGEX = re.compile(
    rf"\bthe\s+(?P<day>{_DAY_TAIL})\s+of\s+(?P<month>{_MONTH_ALT})\b",
    re.IGNORECASE,
)

# "October [the] twentieth [,] [twenty twenty five]" (day, plus optional year, after the month)
_DATE_MONTH_REGEX = re.compile(
    rf"\b(?P<month>{_MONTH_ALT})\b(?:\s+the)?\s+(?P<phrase>{_DAY_TAIL})"
    rf"(?:\s*,\s*(?P<year_comma>{_YEAR_TAIL})|\s+(?P<year_space>{_YEAR_TAIL}))?",
    re.IGNORECASE,
)


def _spoken_year(text: str):
    """Parse a spoken / numeric year phrase into a 4-digit year, or None."""
    phrase = text.strip().strip(",").strip().lower()
    if not phrase:
        return None
    if phrase.isdigit():
        year = int(phrase)
        return year if 1000 <= year <= 2999 else None
    year = _parse_year(phrase.replace("-", " "))
    if year is None or not (1000 <= year <= 2999):
        return None
    return year


def _spoken_day(tokens):
    """Parse a leading day-of-month from number tokens.

    Returns ``(day, rest_tokens, is_ordinal)``; ``day`` is None when the tokens do
    not begin with a plausible day.
    """
    for size in range(min(4, len(tokens)), 0, -1):
        parsed = _parse_ordinal(tokens[:size])
        if parsed and 1 <= parsed[0] <= 31:
            return parsed[0], tokens[size:], True
    for size in range(min(3, len(tokens)), 0, -1):
        day = _parse_cardinal(tokens[:size])
        if day is not None and 1 <= day <= 31:
            return day, tokens[size:], False
    return None, tokens, False


def _title_month(month: str) -> str:
    """Capitalize a month name for date output ("october" -> "October")."""
    return month.capitalize()


def _date_of_month_repl(m: re.Match) -> str:
    """Rewrite "the fourth of July" -> "the 4th of July"."""
    phrase = m.group("day").strip()
    dm = _DAY_DIGIT_SPLIT.match(phrase)
    if dm:
        day = int(dm.group(1))
    else:
        tokens = [t.lower() for t in phrase.replace("-", " ").split()]
        parsed = _parse_ordinal(tokens)
        day = parsed[0] if parsed else _parse_cardinal(tokens)
    if day is None or not 1 <= day <= 31:
        return m.group(0)
    return f"the {day}{_ordinal_suffix(day)} of {_title_month(m.group('month'))}"


def _date_month_repl(m: re.Match) -> str:
    """Rewrite "<Month> twentieth [twenty twenty five]" -> "<Month> 20th[, 2025]"."""
    original = m.group(0)
    month = m.group("month")
    phrase = m.group("phrase").strip()
    year_group = m.group("year_comma") or m.group("year_space")

    day = None
    is_ordinal_day = False
    year = _spoken_year(year_group) if year_group else None
    if year_group and year is None:
        return original

    dm = _DAY_DIGIT_SPLIT.match(phrase)
    if dm:
        number = int(dm.group(1))
        if len(dm.group(1)) == 4 and not dm.group(2):
            # "October 2025" is a month + year, never a day.
            if year is not None or not 1000 <= number <= 2999:
                return original
            year = number
        elif 1 <= number <= 31:
            day, is_ordinal_day = number, bool(dm.group(2))
        else:
            return original
    else:
        tokens = [t.lower() for t in phrase.replace("-", " ").split()]
        # A bare spoken year after the month ("October twenty twenty five") has no day.
        whole_year = _spoken_year(" ".join(tokens)) if len(tokens) > 1 else None
        if whole_year is not None:
            if year is not None:
                return original
            year = whole_year
        else:
            day, rest, is_ordinal_day = _spoken_day(tokens)
            if day is None:
                return original
            if rest:
                if year is not None:
                    return original
                year = _spoken_year(" ".join(rest))
                if year is None:
                    return original

    if day is not None and year is None:
        # "March"/"May" are ordinary verbs too: "May one of you ...",
        # "we march twenty miles", "you may second that motion" must stay prose, so
        # an ambiguous month needs a clearly date-like context -- capitalized, or
        # after a date lead-in -- for a day of *either* kind. Ordinals are included
        # because "first/second/third/fourth" are verbs in exactly the same way.
        if month.lower() in _AMBIGUOUS_MONTHS and not (
            month[:1].isupper()
            or _prev_word_before(m.string, m.start("month")) in _DATE_LEAD_WORDS
        ):
            return original
        # A bare cardinal day is weaker evidence than an ordinal, so "May one" and
        # "may twenty" need the extra tail check below even when capitalized.
        if not is_ordinal_day:
            if month.lower() in _AMBIGUOUS_MONTHS and day < 2:
                return original
            # A cardinal day must terminate the date ("in October twenty people
            # came" is prose, not "October 20th people").
            following = _next_token_after(m.string, m.end())
            if following and following not in _DATE_TAIL_WORDS:
                return original

    title = _title_month(month)
    if day is None:
        if year is None:
            return original
        return f"{title} {year}"
    if year is None:
        return f"{title} {day}{_ordinal_suffix(day)}"
    return f"{title} {day}{_ordinal_suffix(day)}, {year}"


def format_dates(text: str, mode: str | None = None) -> str:
    """Normalize spoken dates so the day always carries an ordinal numeral.

    Active in ``auto`` and ``digits`` modes; ``words`` mode is left spelled out.
    """
    if not text:
        return text
    if (mode or _effective_number_mode()) == "words":
        return text
    # Cheap gate: both patterns below require a month name, so most utterances skip
    # the regex work entirely (a substring test is far cheaper than either search).
    text_lower = text.lower()
    if not any(month in text_lower for month in _MONTH_NAMES):
        return text
    if _DATE_OF_MONTH_REGEX.search(text):
        text = _DATE_OF_MONTH_REGEX.sub(_date_of_month_repl, text)
    if _DATE_MONTH_REGEX.search(text):
        text = _DATE_MONTH_REGEX.sub(_date_month_repl, text)
    return text


# ---------------------------------------------------------------------------
# Serial Number, NATO Phonetic & Spell Command Processing
# ---------------------------------------------------------------------------

_serial_collapse: bool = True
_spell_command: bool = True


def get_serial_collapse() -> bool:
    """Return whether serial numbers and alphanumeric codes collapse without spaces."""
    env = os.environ.get("VT_SERIAL_COLLAPSE")
    if env is not None and env.strip() != "":
        return env.strip().lower() in ("1", "true", "yes", "on", "collapsed")
    return _serial_collapse


def set_serial_collapse(collapse) -> None:
    """Set runtime serial number collapsing (True: 'ABC123', False: 'A B C 123')."""
    global _serial_collapse
    if isinstance(collapse, str):
        _serial_collapse = collapse.strip().lower() in ("1", "true", "yes", "on", "collapsed")
    else:
        _serial_collapse = bool(collapse)


def get_spell_command() -> bool:
    """Return whether the verbal 'spell' / 'spelled' command is enabled."""
    env = os.environ.get("VT_SPELL_COMMAND")
    if env is not None and env.strip() != "":
        return env.strip().lower() in ("1", "true", "yes", "on")
    return _spell_command


def set_spell_command(enabled) -> None:
    """Enable or disable verbal 'spell' command processing."""
    global _spell_command
    if isinstance(enabled, str):
        _spell_command = enabled.strip().lower() in ("1", "true", "yes", "on")
    else:
        _spell_command = bool(enabled)


NATO_PHONETIC = {
    "alpha": "A", "alfa": "A",
    "bravo": "B",
    "charlie": "C",
    "delta": "D",
    "echo": "E",
    "foxtrot": "F",
    "golf": "G",
    "hotel": "H",
    "india": "I",
    "juliet": "J", "juliett": "J",
    "kilo": "K",
    "lima": "L",
    "mike": "M",
    "november": "N",
    "oscar": "O",
    "papa": "P",
    "quebec": "Q",
    "romeo": "R",
    "sierra": "S",
    "tango": "T",
    "uniform": "U",
    "victor": "V",
    "whiskey": "W", "whisky": "W",
    "xray": "X", "x-ray": "X",
    "yankee": "Y",
    "zulu": "Z",
}

_NATO_ALT = "|".join(sorted(NATO_PHONETIC.keys(), key=len, reverse=True))

_NATO_COMMON_WORDS = frozenset({
    "hotel", "echo", "delta", "uniform", "golf", "mike", "whiskey",
    "november", "victor", "oscar", "charlie", "tango", "india"
})

_SERIAL_TRIGGER_WORDS = (
    r"serial(?:\s+number)?|"
    r"model(?:\s+number)?|"
    r"part(?:\s+number)?|"
    r"code|"
    r"license(?:\s+plate)?|"
    r"vin(?:\s+number)?|"
    r"tracking(?:\s+number)?"
)

_SERIAL_LETTER = r"(?<![\w'’])[a-zA-Z](?![\w'’])"
_SERIAL_DIGITS = r"(?<![\w'’])\d+(?![\w'’])"
_SERIAL_UNIT = rf"(?:{_SERIAL_LETTER}|{_SERIAL_DIGITS}|\b(?:{_NATO_ALT})\b|\b(?:{_DIGIT_WORD_ALT})\b)"

_SPELL_TOKEN = rf"(?:{_SERIAL_LETTER}|{_SERIAL_DIGITS}|\b(?:{_NATO_ALT})\b|\b(?:{_DIGIT_WORD_ALT})\b)"

_SPELL_CMD_REGEX = re.compile(
    rf"(^|(?<=[.?!,;:–—]\s))(?:please\s+)?(?:spell|spelled)(?:\s+out)?\s+({_SPELL_TOKEN}(?:[\s-]+{_SPELL_TOKEN})*)\b",
    re.IGNORECASE
)

_MID_SPELLED_REGEX = re.compile(
    rf"\b(spelled(?:\s+out)?)\s+({_SPELL_TOKEN}(?:[\s-]+{_SPELL_TOKEN})*)\b",
    re.IGNORECASE
)

_TRIGGERED_SERIAL_REGEX = re.compile(
    rf"\b({_SERIAL_TRIGGER_WORDS})\s+({_SERIAL_UNIT}(?:[\s-]+{_SERIAL_UNIT})*)(?![\w'’])",
    re.IGNORECASE
)

_UNTRIGGERED_SERIAL_REGEX = re.compile(
    rf"(?<![\w'’])({_SERIAL_UNIT}(?:[\s-]+{_SERIAL_UNIT})+)(?![\w'’])",
    re.IGNORECASE
)

_BARE_SERIAL_OR_TRIGGER_REGEX = re.compile(
    rf"^(?:(?:{_SERIAL_TRIGGER_WORDS})\s+)?[A-Za-z0-9_-]+$",
    re.IGNORECASE
)


def _convert_spell_token(t: str) -> str:
    tl = t.lower()
    if tl in NATO_PHONETIC:
        return NATO_PHONETIC[tl]
    if len(t) == 1 and t.isalpha():
        return t.upper()
    if tl in ("zero", "oh"):
        return "0"
    if tl in _DIGIT_WORDS:
        return _DIGIT_WORDS[tl]
    if t.isdigit():
        return t
    return t.upper()


def _format_spell_tokens(raw: str, collapse: bool) -> str:
    toks = [w for w in re.split(r"[\s-]+", raw) if w]
    converted = [_convert_spell_token(w) for w in toks]
    return "".join(converted) if collapse else " ".join(converted)


def process_spell_commands(text: str, enabled: bool | None = None, collapse: bool | None = None) -> str:
    """Process verbal 'spell' / 'spelled' commands into formatted text."""
    if not text or "spell" not in text.lower():
        return text
    if enabled is None:
        enabled = get_spell_command()
    if not enabled:
        return text
    if collapse is None:
        collapse = get_serial_collapse()

    def _repl_cmd(m):
        prefix = m.group(1)
        raw = m.group(2)
        toks = [w for w in re.split(r"[\s-]+", raw) if w]
        if len(toks) >= 2 or (len(toks) == 1 and toks[0].lower() in NATO_PHONETIC):
            return prefix + _format_spell_tokens(raw, collapse)
        return m.group(0)

    res = _SPELL_CMD_REGEX.sub(_repl_cmd, text)

    def _repl_mid(m):
        trig = m.group(1)
        raw = m.group(2)
        toks = [w for w in re.split(r"[\s-]+", raw) if w]
        if len(toks) >= 2 or (len(toks) == 1 and toks[0].lower() in NATO_PHONETIC):
            return f"{trig} {_format_spell_tokens(raw, collapse)}"
        return m.group(0)

    return _MID_SPELLED_REGEX.sub(_repl_mid, res)


def _convert_serial_token(t: str) -> str:
    tl = t.lower()
    if tl in NATO_PHONETIC:
        return NATO_PHONETIC[tl]
    if len(t) == 1 and t.isalpha():
        return t.upper()
    if tl in _DIGIT_WORDS:
        return _DIGIT_WORDS[tl]
    if t.isdigit():
        return t
    return t


def _format_serial_tokens(raw: str, collapse: bool) -> str:
    toks = [w for w in re.split(r"[\s-]+", raw) if w]
    converted = [_convert_serial_token(w) for w in toks]
    return "".join(converted) if collapse else " ".join(converted)


#: English words that are a single letter. A run of single letters drawn
#: *entirely* from this set is prose, not an initialism - see Case 3 below.
#: "a" and "I" are ordinary words; "O" is a vocative ("O Canada").
_ENGLISH_SINGLE_LETTER_WORDS = frozenset({"a", "i", "o"})


def _is_valid_untriggered_serial(raw: str) -> bool:
    toks = [w for w in re.split(r"[\s-]+", raw) if w]
    if len(toks) < 2:
        return False
    lower_toks = [t.lower() for t in toks]

    # Guard an English article adjacent to a number at either end of the run:
    # 'a 2', but also '170 a month', 'costs 20 a year'. Spoken quantities
    # followed by the indefinite article are prose, never a serial number.
    # Interior articles stay (e.g. 'W P A 2' -> 'WPA2').
    number_like = [t.isdigit() or t in _DIGIT_WORDS for t in lower_toks]
    for idx, tok in enumerate(lower_toks):
        if tok not in ("a", "an"):
            continue
        if idx not in (0, len(lower_toks) - 1):
            continue
        if (idx > 0 and number_like[idx - 1]) or (
            idx + 1 < len(number_like) and number_like[idx + 1]
        ):
            return False

    # Guard 2-token English phrases: 'a hotel', 'a uniform', 'a 2', 'I 2', etc.
    if len(toks) == 2:
        if lower_toks[0] in ("a", "an", "i") and lower_toks[1] in _NATO_COMMON_WORDS:
            return False
        if lower_toks[0] in ("a", "an", "i") and (lower_toks[1].isdigit() or lower_toks[1] in _DIGIT_WORDS):
            return False
        if lower_toks[0] in ("a", "an", "i") and len(lower_toks[1]) == 1 and lower_toks[1].isalpha():
            return False

    # Avoid pure digits (already handled by digit strings / phone numbers)
    if all(t.isdigit() or t.lower() in _DIGIT_WORDS for t in toks):
        return False

    # Case 1: Mixed letters/NATO and digits (e.g. 'XK94J', 'ABC123', 'WPA2', '45B90', 'F150', 'Hotel 4', 'Kilo 9')
    has_digit = any(t.isdigit() or t.lower() in _DIGIT_WORDS for t in toks)
    # A single English word-letter ('a', 'i', 'o') is not evidence of a code.
    # "oh" means zero, so "oh I see" looked alphanumeric and collapsed to "0I"
    # - the pronoun beside a number word, destroyed. A real identifier always
    # has another letter or a NATO word to carry it ('F 1 5 0', 'W P A 2').
    has_letter_or_nato = any(
        (len(t) == 1 and t.isalpha() and t.lower() not in _ENGLISH_SINGLE_LETTER_WORDS)
        or t.lower() in NATO_PHONETIC
        for t in toks
    )
    if has_digit and has_letter_or_nato:
        return True

    # Case 2: 3+ NATO words (e.g. 'alpha bravo charlie'). Two are not enough:
    # "the delta hotel", "the victor hotel" and "the alpha bravo test" are
    # ordinary prose, and collapsing them deleted the words the user said.
    # The triggered path does not consult this function, so "code Sierra
    # Tango" still collapses.
    nato_count = sum(1 for t in lower_toks if t in NATO_PHONETIC)
    if nato_count >= 3:
        return True

    # Case 3: 2+ single letters (e.g. 'FBI', 'KGB', 'CPU', 'ABC')
    all_single_letters = all(len(t) == 1 and t.isalpha() for t in toks)
    if all_single_letters:
        # A run made *entirely* of English single-letter words is prose, not an
        # initialism: "I I I think" is three pronouns and "a a a" is a stutter,
        # whereas "A B C" or "F B I" really are initialisms. "O" was already
        # safe, but by accident - "o" means zero in _DIGIT_WORDS, so "O O O"
        # was exempted as a digit run by the guard above, not by any intent.
        #
        # This generalises the previous guard, which only covered the 2-token
        # case ("I I" was safe, "I I I" collapsed to "III").
        #
        # Known cost: an all-{a,i,o} run is now left alone, so a dictated
        # "A I O" no longer becomes "AIO". That is the ambiguous set by
        # definition, and a trigger word restores it: the triggered path does
        # not consult this function, so "the code is A I O" still collapses.
        if all(t in _ENGLISH_SINGLE_LETTER_WORDS for t in lower_toks):
            return False
        return True

    return False


_SERIAL_FAST_TRIGGER_WORDS = frozenset({
    "serial", "model", "part", "code", "codes", "license", "vin", "tracking",
    "plate", "plates",
})

_SERIAL_TOKEN_STRIP = ".,;:!?\"'()[]{}–—"


def _has_serial_candidate(text_lower: str) -> bool:
    """Cheap pre-scan: only run the serial regexes when a standalone single letter,
    a NATO word, or a trigger noun is present.

    Plain prose pays a single token pass (~0.5 us) instead of several large
    alternation regex scans. Tokens that already end in a letter/digit need no
    punctuation stripping, which keeps the common path allocation-free.
    """
    nato = NATO_PHONETIC
    triggers = _SERIAL_FAST_TRIGGER_WORDS
    for raw in text_lower.split():
        if len(raw) == 1:
            if raw.isalpha():
                return True
            continue
        if raw in nato or raw in triggers:
            return True
        if raw[-1].isalnum():
            continue
        tok = raw.strip(_SERIAL_TOKEN_STRIP)
        if len(tok) == 1 and tok.isalpha():
            return True
        if tok in nato or tok in triggers:
            return True
    return False


def process_serial_numbers(text: str, collapse: bool | None = None) -> str:
    """Detect and format serial numbers, model codes, and NATO phonetic strings."""
    if not text or len(text) < 3:
        return text
    if not _has_serial_candidate(text.lower()):
        return text
    if collapse is None:
        collapse = get_serial_collapse()

    def _repl_trig(m):
        trig = m.group(1)
        raw = m.group(2)
        toks = [w for w in re.split(r"[\s-]+", raw) if w]
        if not toks:
            return m.group(0)
        formatted = _format_serial_tokens(raw, collapse)
        return f"{trig} {formatted}"

    res = _TRIGGERED_SERIAL_REGEX.sub(_repl_trig, text)

    def _repl_untrig(m):
        raw = m.group(1)
        if _is_valid_untriggered_serial(raw):
            return _format_serial_tokens(raw, collapse)
        return m.group(0)

    res = _UNTRIGGERED_SERIAL_REGEX.sub(_repl_untrig, res)
    return res


# ---------------------------------------------------------------------------
# Punctuation & Formatting Modes
# ---------------------------------------------------------------------------
# 1. "full": standard casing & terminal punctuation (default)
# 2. "no_terminal_period" (semi-formal): internal punctuation kept, no trailing period
# 3. "no_punctuation": all punctuation stripped, casing preserved
# 4. "lowercase_no_punctuation": all punctuation stripped and lowercased
_PUNCTUATION_MODE = "full"


def set_punctuation_mode(mode: str) -> None:
    """Set global punctuation mode."""
    global _PUNCTUATION_MODE
    if mode:
        _PUNCTUATION_MODE = str(mode).strip().lower()


def get_punctuation_mode() -> str:
    """Get global punctuation mode."""
    return _PUNCTUATION_MODE


def _strip_punctuation(text: str) -> str:
    """Remove punctuation while preserving intra-token separators.

    Decimals (``3.14``), IPs (``192.168.1.10``), paths (``/etc/nixos``) and
    contractions (``don't``) keep their separators; everything else is dropped.
    Line structure and a leading ``- ``/``1. `` list marker survive, so a list
    built by :func:`process_structure_blocks` is not flattened back into prose.
    """
    def _strip_chunk(chunk: str) -> str:
        def _keep_or_drop(m: re.Match) -> str:
            ch = m.group(0)
            if ch == "-":
                return ch
            start, end = m.start(), m.end()
            before = chunk[start - 1] if start > 0 else ""
            after = chunk[end] if end < len(chunk) else ""
            if before.isalnum() and after.isalnum():
                return ch
            if ch in "/." and not before.isalnum() and after.isalnum():
                return ch
            return ""

        return " ".join(re.sub(r"[^\w\s-]", _keep_or_drop, chunk).split())

    stripped_lines = []
    for line in text.split("\n"):
        marker = _LIST_MARKER_PREFIX_REGEX.match(line)
        prefix = marker.group(0) if marker else ""
        stripped_lines.append((prefix + _strip_chunk(line[len(prefix):])).rstrip())
    return "\n".join(stripped_lines)
def apply_punctuation_mode(text: str, mode: str | None = None) -> str:
    """Format transcribed text according to the selected mode preset.

    Presets:
      - default (standard): standard capitalization, grammar, and terminal/internal punctuation.
      - casual (no_terminal_period): internal punctuation and capitalization, but no trailing period.
      - autocorrect: phone-style capitalization (sentence starts, capital 'I'), with punctuation stripped.
      - aesthetic_lowercase: all lowercase (even 'i'), but internal/expressive punctuation kept (no trailing period).
      - gen_z (pure_gen_z): all lowercase, zero punctuation, zero grammar enforcement.

    The behaviour above, the sentence used to demonstrate it, and the difference
    matrix between the presets are specified in ``docs/mode_presets.md`` and
    locked down by ``tests/shared/test_mode_presets.py``. Update those together
    with any change here.
    """
    if not text:
        return text
    mode_str = (mode or _PUNCTUATION_MODE or "full").strip().lower().replace("-", "_")

    if mode_str in ("default", "full", "standard"):
        return text

    elif mode_str in ("casual", "no_terminal_period", "semi_formal", "no_period", "no_ending_period"):
        trimmed = text.rstrip()
        if trimmed.endswith("."):
            return trimmed.rstrip(". ")
        return trimmed

    elif mode_str in ("autocorrect", "phone", "no_punctuation", "none", "no_punct"):
        # Autocorrect / phone-style: strip punctuation while preserving intra-token separators (e.g. don't)
        stripped = _strip_punctuation(text)
        # Ensure standalone 'i' or contractions like "i'm" are capitalized
        capped = re.sub(r"\bi\b", "I", stripped)
        capped = re.sub(r"\bi'([a-zA-Z]+)\b", r"I'\1", capped)
        if capped and capped[0].islower():
            capped = capped[0].upper() + capped[1:]
        return capped

    elif mode_str in ("aesthetic_lowercase", "aesthetic", "lowercase_punct", "lower_punct"):
        # Aesthetic lowercase: lowercase everything, keep punctuation, drop trailing period
        lowered = text.lower().rstrip()
        if lowered.endswith("."):
            lowered = lowered.rstrip(". ")
        return lowered

    elif mode_str in ("gen_z", "genz", "pure_gen_z", "lowercase_no_punctuation", "lowercase_no_punct"):
        # Pure Gen Z: all lowercase, zero punctuation
        return _strip_punctuation(text.lower())

    return text


# ---------------------------------------------------------------------------
# High-Speed Trie-Compacted Custom Word & Phrase Dictionary Replacer
# ---------------------------------------------------------------------------
# Replaces custom words and multi-word phrases (e.g. "pull request" -> "PR",
# "v l l m" -> "vLLM", "github" -> "GitHub") in ~0.005 ms using a single-pass
# C-level Trie-compacted regex with word boundaries.



_CUSTOM_DICTIONARY: dict[str, str] = {}
_CUSTOM_DICT_REPLACER = None
_CUSTOM_DICT_INITIALIZED = False
HOMOPHONE_REPAIR_PATTERNS: list[tuple[re.Pattern, str]] = []


class ContextualRule:
    """A context-aware word replacement rule that checks surrounding triggers and guards."""

    def __init__(
        self,
        target: str,
        spoken: list[str],
        triggers_before: list[str] | None = None,
        triggers_after: list[str] | None = None,
        guards: list[str] | None = None,
    ):
        self.target = str(target).strip()
        self.spoken = [" ".join(str(s).strip().split()).lower() for s in (spoken or []) if str(s).strip()]
        self.triggers_before = [" ".join(str(b).strip().split()).lower() for b in (triggers_before or []) if str(b).strip()]
        self.triggers_after = [" ".join(str(a).strip().split()).lower() for a in (triggers_after or []) if str(a).strip()]
        self.guards = [" ".join(str(g).strip().split()).lower() for g in (guards or []) if str(g).strip()]

        # Compile guard regex (negative lookahead/lookbehind filter for standard English)
        self.guard_pattern = None
        if self.guards:
            guards_escaped = "|".join(re.escape(g) for g in sorted(self.guards, key=len, reverse=True))
            self.guard_pattern = re.compile(rf"(?<!\w)({guards_escaped})(?!\w)", re.IGNORECASE)

        # Compile trigger patterns
        self.patterns: list[tuple[str, re.Pattern]] = []
        if self.triggers_before and self.spoken:
            bef_esc = "|".join(re.escape(b) for b in sorted(self.triggers_before, key=len, reverse=True))
            spk_esc = "|".join(re.escape(s) for s in sorted(self.spoken, key=len, reverse=True))
            # Matches: <triggers_before> (optional filler like "it", "code", "changes") <spoken>
            p = re.compile(
                rf"(?<!\w)({bef_esc})\s+(?:(?:it|changes|code|branch)\s+)?({spk_esc})(?!\w)",
                re.IGNORECASE,
            )
            self.patterns.append(("before", p))

        if self.triggers_after and self.spoken:
            aft_esc = "|".join(re.escape(a) for a in sorted(self.triggers_after, key=len, reverse=True))
            spk_esc = "|".join(re.escape(s) for s in sorted(self.spoken, key=len, reverse=True))
            p = re.compile(rf"(?<!\w)({spk_esc})\s+({aft_esc})(?!\w)", re.IGNORECASE)
            self.patterns.append(("after", p))

    @classmethod
    def from_dict(cls, rule: dict) -> "ContextualRule":
        spoken = rule.get("spoken") or []
        return cls(
            target=rule.get("target", ""),
            spoken=spoken if isinstance(spoken, list) else [spoken],
            triggers_before=rule.get("triggers_before") or rule.get("before"),
            triggers_after=rule.get("triggers_after") or rule.get("after"),
            guards=rule.get("guards") or rule.get("protect"),
        )

    def apply(self, text: str) -> str:
        text_lower = text.lower()
        if not any(s in text_lower for s in self.spoken):
            return text

        if self.guard_pattern and self.guard_pattern.search(text):
            return text

        for kind, pat in self.patterns:
            if kind == "before":
                # A function replacement, not a template: `target` is user data,
                # and in a template a backslash is a back-reference ("\1" echoed
                # the matched text) or a bad escape (raise PatternError, which the
                # ASR caller swallows into an empty transcript).
                text = pat.sub(lambda m: f"{m.group(1)} {self.target}", text)
            elif kind == "after":
                text = pat.sub(lambda m: f"{self.target} {m.group(2)}", text)
        return text

_CONTEXTUAL_RULES: list[ContextualRule] = []


def set_contextual_rules(rules: list[dict | ContextualRule] | None) -> None:
    """Set and compile contextual word/phrase rules."""
    global _CONTEXTUAL_RULES
    if not rules:
        _CONTEXTUAL_RULES = []
        return

    compiled = []
    for r in rules:
        if isinstance(r, ContextualRule):
            compiled.append(r)
        elif isinstance(r, dict):
            target = r.get("target")
            spoken = r.get("spoken")
            if target and spoken:
                compiled.append(
                    ContextualRule(
                        target=target,
                        spoken=spoken if isinstance(spoken, list) else [spoken],
                        triggers_before=r.get("triggers_before") or r.get("before"),
                        triggers_after=r.get("triggers_after") or r.get("after"),
                        guards=r.get("guards") or r.get("protect"),
                    )
                )
    _CONTEXTUAL_RULES = compiled


#: The inline ``dictionary:`` block from the user's config, held as its own
#: layer. It is merged by :func:`load_merged_dictionaries` rather than pushed
#: through :func:`set_custom_dictionary`, because that marks the dictionaries as
#: already loaded and the file layers are then never read -- so configuring an
#: inline map silently disabled both the shipped dictionary and the personal one
#: the CLI writes (measured: 167 entries became 1).
_INLINE_DICTIONARY: dict[str, str] = {}


def set_inline_dictionary(mapping: dict[str, str] | None) -> None:
    """Set the config-file dictionary layer; the merge rebuilds on next use."""
    global _INLINE_DICTIONARY, _CUSTOM_DICT_INITIALIZED
    _INLINE_DICTIONARY = dict(mapping or {})
    _CUSTOM_DICT_INITIALIZED = False


_CODE_TOKEN_BEFORE_REGEX = re.compile(r"(?:[./\\@~]|(?<!\S)--?)\Z")
_CODE_TOKEN_AFTER_REGEX = re.compile(r"[./\\@]\w|://")


def _is_part_of_code_token(text: str, start: int, end: int) -> bool:
    """True when ``text[start:end]`` sits inside a path, URL, filename or flag."""
    return bool(
        _CODE_TOKEN_BEFORE_REGEX.search(text, max(0, start - 3), start)
        or _CODE_TOKEN_AFTER_REGEX.match(text, end)
    )


def set_custom_dictionary(mapping: dict[str, str] | None) -> None:
    """
    Sets and compiles the custom word/phrase replacement dictionary.
    Compiles phrases into a ~0.005 ms Trie-compacted regex pattern.
    """
    global _CUSTOM_DICTIONARY, _CUSTOM_DICT_REPLACER, _CUSTOM_DICT_INITIALIZED
    _CUSTOM_DICT_INITIALIZED = True
    if not mapping:
        _CUSTOM_DICTIONARY = {}
        _CUSTOM_DICT_REPLACER = None
        return

    # Clean and normalize keys (single-space whitespace, lowercase, stripped)
    clean_map = {}
    for k, v in mapping.items():
        if k is not None and v is not None:
            clean_k = " ".join(str(k).strip().split()).lower()
            if clean_k:
                clean_map[clean_k] = str(v)

    _CUSTOM_DICTIONARY = clean_map
    if not _CUSTOM_DICTIONARY:
        _CUSTOM_DICT_REPLACER = None
        return

    # Automatically register capitalized/mixed-case target words to TECHNICAL_ACRONYMS_AND_PROPER_NOUNS
    # so mid-sentence decapitalization won't lower them
    for target in _CUSTOM_DICTIONARY.values():
        for word in target.split():
            clean_w = word.strip(".,!?:;\"'()[]{}")
            if any(c.isupper() for c in clean_w):
                TECHNICAL_ACRONYMS_AND_PROPER_NOUNS.add(clean_w)

    sorted_phrases = sorted(_CUSTOM_DICTIONARY.keys(), key=len, reverse=True)
    trie_body = _build_trie_regex(sorted_phrases)
    pattern = re.compile(rf"(?<!\w)({trie_body})(?!\w)", re.IGNORECASE)

    def _replace(m: re.Match) -> str:
        key = m.group(0).lower()
        value = _CUSTOM_DICTIONARY.get(key, m.group(0))
        # "pseudo code: pseudo code" only shields the compound from the lone
        # "pseudo" entry, so it keeps the casing it arrived with.
        if value == key and key.startswith("pseudo"):
            return m.group(0)
        # Paths, hosts, filenames and flags are case-sensitive: recasing one
        # turned "https://github.com" into "HTTPS://GitHub.com".
        if value.lower() == key and _is_part_of_code_token(m.string, m.start(), m.end()):
            return m.group(0)
        return value

    def _custom_dict_replacer(text):
        return pattern.sub(_replace, text)

    _CUSTOM_DICT_REPLACER = _custom_dict_replacer


def get_custom_dictionary() -> dict[str, str]:
    """Returns a copy of the active custom replacement dictionary."""
    _auto_load_dictionary_if_needed()
    return dict(_CUSTOM_DICTIONARY)


def reset_custom_dictionary() -> None:
    """Resets the custom replacement dictionary and contextual rules to empty."""
    set_custom_dictionary(None)
    set_contextual_rules(None)


def load_custom_dictionary_from_file(
    file_path: str | os.PathLike,
    merge: bool = False,
) -> dict[str, str]:
    """Loads dictionary mappings from a YAML or JSON file and applies them."""
    global _CONTEXTUAL_RULES, _DICT_TRACKED_PATHS_MTIMES
    p = Path(file_path)
    if not p.exists():
        return {}
    try:
        _DICT_TRACKED_PATHS_MTIMES[p] = p.stat().st_mtime
        content = p.read_text(encoding="utf-8")
        if p.suffix in (".yaml", ".yml"):
            try:
                import yaml
                data = yaml.safe_load(content) or {}
            except Exception:
                data = json.loads(content) if content.strip() else {}
        else:
            data = json.loads(content) if content.strip() else {}

        file_mapping = {}
        file_rules = []
        if isinstance(data, dict):
            if "contextual_rules" in data and isinstance(data["contextual_rules"], list):
                file_rules = data["contextual_rules"]
            if "dictionary" in data and isinstance(data["dictionary"], dict):
                file_mapping = data["dictionary"]
            else:
                file_mapping = {k: v for k, v in data.items() if k != "contextual_rules" and isinstance(v, (str, int, float))}

        if merge:
            # The base map has to be there before we merge into it. This is the
            # "first use" for a caller that loads a file without ever cleaning
            # text, so the merge must trigger it itself. Idempotent, and it sets
            # the initialised flag before recursing, so this cannot loop.
            _auto_load_dictionary_if_needed()
            merged_map = dict(_CUSTOM_DICTIONARY)
            merged_map.update(file_mapping)
            set_custom_dictionary(merged_map)
            if file_rules:
                # Merge contextual rules (update matching targets, append new ones)
                rule_objs = [ContextualRule.from_dict(r) for r in file_rules if isinstance(r, dict)]
                existing_rules = list(_CONTEXTUAL_RULES)
                target_map = {r.target.lower(): i for i, r in enumerate(existing_rules)}
                for r in rule_objs:
                    idx = target_map.get(r.target.lower())
                    if idx is not None:
                        existing_rules[idx] = r
                    else:
                        existing_rules.append(r)
                _CONTEXTUAL_RULES = existing_rules
            return merged_map
        else:
            set_contextual_rules(file_rules if file_rules else None)
            set_custom_dictionary(file_mapping)
            return file_mapping
    except Exception as e:
        print(f"⚠️ [post_processor] Error loading dictionary from {file_path}: {e}")
        return {}


_DICT_TRACKED_PATHS_MTIMES: dict[Path, float] = {}


#: Field vocabularies shipped in data/packs, layered over the common dictionary.
VOCABULARY_PACKS = ("tech", "medical", "government")
_ENABLED_PACKS: tuple[str, ...] = ("tech",)


def set_vocabulary_packs(names) -> None:
    """Choose which packs apply; the merge rebuilds on next use."""
    global _ENABLED_PACKS, _CUSTOM_DICT_INITIALIZED
    enabled = tuple(p for p in VOCABULARY_PACKS if p in set(names))
    if enabled != _ENABLED_PACKS:
        _ENABLED_PACKS = enabled
        _CUSTOM_DICT_INITIALIZED = False


def vocabulary_pack_path(name: str) -> Path:
    return Path(__file__).resolve().parent / "data" / "packs" / f"{name}.yaml"


def load_shipped_dictionary(common_path: str | os.PathLike) -> dict[str, str]:
    """A common dictionary plus the Tech pack and nothing of the user's: the
    fixed vocabulary that tests and the scorer measure against."""
    load_custom_dictionary_from_file(common_path)
    return load_custom_dictionary_from_file(vocabulary_pack_path("tech"), merge=True)


def load_merged_dictionaries() -> tuple[dict[str, str], list[dict[str, Any]]]:
    """
    Loads and merges all configured dictionary layers in order of precedence:
    1. Common / shared dictionary (config/dictionary.yaml)
    2. Config-level dictionary (config/config.yaml or inline dictionary_file)
    3. Personal / local dictionary (config/dictionary.local.yaml)

    The per-user paths are the ones the dictionary CLI writes
    (``dictionary.get_common_dictionary_path`` /
    ``dictionary.get_local_dictionary_path``), so a read-only install (Nix store,
    AppImage, PyInstaller ``.exe``) reads exactly the files the CLI created.

    Every candidate is anchored - to the checkout root or the per-user data dir -
    and none is CWD-relative. A ``config/dictionary.yaml`` or ``dictionary.yaml``
    in the directory the app happens to be launched from used to win outright,
    which meant any process able to drop a file there silently rewrote the word
    substitutions applied to the user's dictation. That is the same CWD trust
    ``t2.get_config_file`` and the dictionary CLI paths already dropped.
    """
    global _DICT_TRACKED_PATHS_MTIMES
    # The checkout root, found the same way the CLI finds it. A Nix store,
    # AppImage or PyInstaller tree has no repository marker, so this is None
    # there and the checkout-relative candidates below are skipped.
    try:
        from voice_transcriber import paths
        _repo = paths.find_repo_root()
    except Exception:
        _repo = None
    repo_root = Path(_repo) if _repo else None

    # The canonical per-user dictionary paths, shared with the CLI so the two
    # cannot drift apart.
    try:
        import dictionary as _dictionary
        per_user_common = _dictionary.get_common_dictionary_path()
        per_user_local = _dictionary.get_local_dictionary_path()
    except Exception:
        per_user_common = per_user_local = None

    merged_map: dict[str, str] = {}
    merged_rules: list[dict[str, Any]] = []
    new_mtimes: dict[Path, float] = {}

    def _parse_file(p: Path) -> tuple[dict[str, str], list[dict[str, Any]]]:
        if not p.exists():
            return {}, []
        try:
            new_mtimes[p] = p.stat().st_mtime
            content = p.read_text(encoding="utf-8")
            if p.suffix in (".yaml", ".yml"):
                try:
                    import yaml
                    data = yaml.safe_load(content) or {}
                except Exception:
                    data = json.loads(content) if content.strip() else {}
            else:
                data = json.loads(content) if content.strip() else {}

            if not isinstance(data, dict):
                return {}, []

            f_map = {}
            if "dictionary" in data and isinstance(data["dictionary"], dict):
                f_map = {str(k): str(v) for k, v in data["dictionary"].items()}
            elif "dictionary" in p.name:
                f_map = {str(k): str(v) for k, v in data.items() if k != "contextual_rules" and isinstance(v, (str, int, float))}

            f_rules = []
            if "contextual_rules" in data and isinstance(data["contextual_rules"], list):
                f_rules = [r for r in data["contextual_rules"] if isinstance(r, dict)]

            return f_map, f_rules
        except Exception:
            return {}, []

    def _merge_in(f_map: dict[str, str], f_rules: list[dict[str, Any]]):
        merged_map.update(f_map)
        if f_rules:
            existing_targets = {r.get("target", "").lower(): i for i, r in enumerate(merged_rules)}
            for r in f_rules:
                t = r.get("target", "").lower()
                if t in existing_targets:
                    merged_rules[existing_targets[t]] = r
                else:
                    merged_rules.append(r)
                    existing_targets[t] = len(merged_rules) - 1

    # 1. Common / tracked dictionary candidates
    common_candidates = []
    if repo_root:
        common_candidates += [
            repo_root / "config" / "dictionary.yaml",
            repo_root / "config" / "dictionary.yml",
            repo_root / "config" / "dictionary.json",
        ]
    if per_user_common:
        common_candidates.append(per_user_common)
    for c in common_candidates:
        if c.exists():
            f_map, f_rules = _parse_file(c)
            _merge_in(f_map, f_rules)
            break

    # Field vocabularies: below the user's own layers, so those always win.
    for name in _ENABLED_PACKS:
        _merge_in(*_parse_file(vocabulary_pack_path(name)))

    # 2. Config file candidates (config.yaml): the checkout's config only. The
    #    per-user config is not read here because the app's own config loader
    #    (`t2`) is the single owner of that, and reading the same key twice was
    #    never the intended contract.
    config_candidates = []
    if repo_root:
        config_candidates.append(repo_root / "config" / "config.yaml")
    for c in config_candidates:
        if c.exists():
            try:
                new_mtimes[c] = c.stat().st_mtime
                content = c.read_text(encoding="utf-8")
                try:
                    import yaml
                    c_data = yaml.safe_load(content) or {}
                except Exception:
                    c_data = json.loads(content) if content.strip() else {}
                if isinstance(c_data, dict):
                    dict_file = c_data.get("dictionary_file")
                    if dict_file and Path(dict_file).exists():
                        f_map, f_rules = _parse_file(Path(dict_file))
                        _merge_in(f_map, f_rules)
                    elif "dictionary" in c_data and isinstance(c_data["dictionary"], dict):
                        _merge_in(c_data["dictionary"], [])
            except Exception:
                pass
            break

    # 2. The config file's inline dictionary: the documented middle layer.
    if _INLINE_DICTIONARY:
        _merge_in(dict(_INLINE_DICTIONARY), [])

    # 3. Personal / local (gitignored) dictionary candidates
    local_candidates = []
    if per_user_local:
        local_candidates.append(per_user_local)
    if repo_root:
        local_candidates += [
            repo_root / "config" / "personal" / "dictionary.yaml",
            repo_root / "config" / "personal" / "dictionary.local.yaml",
            repo_root / "config" / "dictionary.local.yaml",
            repo_root / "config" / "dictionary.user.yaml",
        ]
    try:
        from voice_transcriber import paths
        local_candidates.append(Path(paths.get_data_dir()) / "dictionary.yaml")
    except Exception:
        # Without the data-dir resolver, skip this legacy fallback rather than
        # reading a CWD-relative path (an empty XDG_DATA_HOME used to do that).
        pass
    for c in local_candidates:
        if not c.exists():
            # Watched while absent, so a file created later is picked up.
            new_mtimes[c] = None
        else:
            f_map, f_rules = _parse_file(c)
            _merge_in(f_map, f_rules)
            break

    _DICT_TRACKED_PATHS_MTIMES = new_mtimes
    set_custom_dictionary(merged_map if merged_map else None)
    set_contextual_rules(merged_rules if merged_rules else None)
    return merged_map, merged_rules


def _check_and_reload_dictionary_if_changed() -> None:
    """Checks if any dictionary file was modified and reloads if needed (~1 us check)."""
    global _DICT_TRACKED_PATHS_MTIMES
    try:
        if not _DICT_TRACKED_PATHS_MTIMES:
            return
        for p, old_mtime in _DICT_TRACKED_PATHS_MTIMES.items():
            if (p.stat().st_mtime if p.exists() else None) != old_mtime:
                load_merged_dictionaries()
                return
    except Exception:
        pass


def _auto_load_dictionary_if_needed() -> None:
    """Auto-detects and loads dictionaries (common + local merged) on first use.

    Called from the entry points -- ``clean_speech_transcription``,
    ``get_custom_dictionary`` and the merge path -- rather than at module scope.
    Loading at import made importing the cleaner read files and pull in
    ``model_download``, and with it an HTTP client, which breaks the
    offline-first rule for a model-free run (audit §3).
    """
    global _CUSTOM_DICT_INITIALIZED
    if _CUSTOM_DICT_INITIALIZED:
        return
    _CUSTOM_DICT_INITIALIZED = True
    load_merged_dictionaries()


COMMA_DUP_REGEX = re.compile(r"[,]{2,}")
PUNCT_COMMA_REGEX = re.compile(r"([.?!,])\s*,\s*")
COMMA_NO_SPACE_REGEX = re.compile(r",([a-zA-Z])")
SPACE_BEFORE_COMMA_REGEX = re.compile(r"\s+,")
MULTI_SPACE_REGEX = re.compile(r"\s{2,}")
STANDALONE_I_REGEX = re.compile(r"\bi\b")
CONTRACTION_I_REGEX = re.compile(r"\bi('[a-z]+)\b")

_COMMON_FILE_OR_DOMAIN_EXTENSIONS = frozenset({
    "py", "rs", "go", "c", "h", "cpp", "js", "ts", "jsx", "tsx", "html", "css",
    "json", "yaml", "yml", "toml", "xml", "csv", "tsv", "txt", "md", "pdf",
    "png", "jpg", "jpeg", "gif", "svg", "zip", "tar", "gz", "xz", "nix", "conf",
    "cfg", "ini", "env", "lock", "exe", "dll", "so", "dylib", "deb", "rpm", "apk",
    "iso", "img", "bin", "sql", "db", "log", "com", "org", "net", "io", "dev",
    "app", "ai", "co", "us", "uk", "ca", "de", "eu", "me", "info", "biz", "edu", "gov"
})
PERIOD_NO_SPACE_REGEX = re.compile(r"([.?!])([a-zA-Z]+)")


def _normalize_period_no_space(m: re.Match) -> str:
    punct = m.group(1)
    word = m.group(2)
    if word.lower() in _COMMON_FILE_OR_DOMAIN_EXTENSIONS:
        return m.group(0)
    # The whole space-delimited token: a path, or a host ending in a known
    # suffix ("api.example.com"), is not two sentences run together.
    text = m.string
    start = m.start()
    while start and not text[start - 1].isspace():
        start -= 1
    end = m.end()
    while end < len(text) and not text[end].isspace():
        end += 1
    token = text[start:end].rstrip(".,;:!?)")
    suffix = token.rpartition(".")[2].lower()
    if any(c in token for c in "/\\@~") or (
        "." in token and suffix in _COMMON_FILE_OR_DOMAIN_EXTENSIONS
    ):
        return m.group(0)
    new_word = word[0].upper() + word[1:] if word.islower() else word
    return f"{punct} {new_word}"


_HALLUCINATION_KEYWORDS = ("watching", "subtitles", "subscribe")
_MUTTERING_KEYWORDS = ("oop", "whoop", "never")
_FILLER_KEYWORDS = ("um", "uh", "er", "ah")


# ---------------------------------------------------------------------------
# Spoken quotation marks
# ---------------------------------------------------------------------------
# ASR essentially never emits literal quote characters, so quoted speech arrives
# as words. Both markers must be present in the same span before anything is
# rewritten: a lone "quote" is ordinary speech ("this quote is great", "and I
# quote", "I quoted him") and must survive untouched.
_SPOKEN_QUOTE_PATTERN = re.compile(
    r"\b(?:quote|open\s+quote|begin\s+quote)\b\s*[:,]?\s+"
    r"(?P<body>.{2,400}?)"
    r"\s*\b(?:unquote|end\s+quote|close\s+quote)\b",
    re.IGNORECASE | re.DOTALL,
)


_SPOKEN_DASH_REGEX = re.compile(
    r"\b([A-Za-z0-9_-]+)\s+(?:dash|hyphen)\s+([A-Za-z0-9_-]+)\b",
    re.IGNORECASE
)

_COMMON_WORDS_NOT_CODES = frozenset({
    "a", "an", "the", "i", "we", "he", "she", "it", "they", "you",
    "of", "to", "for", "in", "on", "at", "by", "from", "with",
})


def _is_model_or_code_token(tok: str) -> bool:
    if any(c.isdigit() for c in tok):
        return True
    if tok.isupper() and len(tok) >= 2:
        return True
    if len(tok) == 1 and tok.isalpha():
        return True
    if tok.lower() in ("home", "host", "server", "node", "vm", "box"):
        return True
    return False


def process_spoken_dashes(text: str) -> str:
    """Convert spoken 'dash' / 'hyphen' between code, model or hostname tokens to '-'."""
    if not text or ("dash" not in text.lower() and "hyphen" not in text.lower()):
        return text

    def _repl(m: re.Match) -> str:
        t1, t2 = m.group(1), m.group(2)
        if _is_model_or_code_token(t1) or _is_model_or_code_token(t2):
            if t1.lower() in _COMMON_WORDS_NOT_CODES or t2.lower() in _COMMON_WORDS_NOT_CODES:
                return m.group(0)
            return f"{t1}-{t2}"
        return m.group(0)

    res = text
    for _ in range(4):
        new_res = _SPOKEN_DASH_REGEX.sub(_repl, res)
        if new_res == res:
            break
        res = new_res
    return res


def process_spoken_quotes(text: str) -> str:
    """Wrap speech dictated with spoken quotation marks in real quotes.

    ``"he said quote hello unquote to me"`` -> ``'he said "hello" to me'``. A
    "quote" with no matching "unquote"/"end quote" is never rewritten.
    """
    if "quote" not in text.lower():
        return text

    def _wrap(match) -> str:
        body = match.group("body").strip()
        if not body:
            return match.group(0)
        return f'"{body}"'

    return _SPOKEN_QUOTE_PATTERN.sub(_wrap, text)


# ---------------------------------------------------------------------------
# Segment boundaries (a pause beats any word as a cue)
# ---------------------------------------------------------------------------
# The micro-batcher cuts a chunk in silence or at an energy trough, and then
# stitches the transcripts back together — which used to throw the boundary
# away. It now travels with the text as an in-band control character, so it can
# never be typed by accident and needs no new function signatures:
#   HARD — a clean cut in silence: a real pause.
#   SOFT — a forced cut at an energy trough mid-flow: a weaker boundary.
SEGMENT_SENTINEL = "\x1e"
SOFT_SEGMENT_SENTINEL = "\x1f"

# ---------------------------------------------------------------------------
# Structured output: spoken lists, bullets and paragraph breaks
# ---------------------------------------------------------------------------
# "off" (the default) is the identity: unless the user asks for structure this
# stage must not change a single byte. "inline" emits markers but never a
# newline, so it is safe for the typing sinks. "blocks" emits real bullets and
# paragraph breaks and is only safe where the text is pasted rather than typed —
# a newline is an Enter keypress (see docs/formatting.md).
_STRUCTURE_MODE = "off"

_STRUCTURE_MODE_ALIASES = {
    "off": "off", "none": "off", "no": "off", "flat": "off", "disabled": "off",
    "inline": "inline", "dashes": "inline", "safe": "inline", "single_line": "inline",
    "blocks": "blocks", "bullets": "blocks", "full": "blocks", "lists": "blocks",
}


def normalize_structure_mode(value) -> str:
    """Map a user value onto ``off``/``inline``/``blocks``; unknown means off."""
    if value is None:
        return "off"
    key = str(value).strip().lower().replace("-", "_")
    return _STRUCTURE_MODE_ALIASES.get(key, "off")


def set_structure_mode(mode) -> str:
    """Set the global structured-output mode and return the canonical value."""
    global _STRUCTURE_MODE
    _STRUCTURE_MODE = normalize_structure_mode(mode)
    return _STRUCTURE_MODE


def get_structure_mode() -> str:
    return _STRUCTURE_MODE


#: Spoken layout cues. They must follow a clause boundary, so "the new line of
#: GPUs" is never mistaken for a layout instruction.
_SPOKEN_BREAK_REGEX = re.compile(
    r"(?:^|(?<=[.!?,;:]\s))\s*"
    r"(?:new\s+paragraph|new\s+line|next\s+line|bullet\s+point|next\s+bullet)\b[.,:;]?\s*",
    re.IGNORECASE,
)

#: An introducer means "what follows is a list". The colon is the common
#: dictation cue ("I can list them like:").
_LIST_CUE_BODY = (
    r"(?:[:：]|like|as\s+follows|the\s+following(?:\s+things)?|these\s+things|"
    r"here(?:'s|\s+are)\s+the(?:\s+things)?)"
)
#: Scans anywhere, because a list is anchored to its cue, not to a sentence
#: boundary: in "I can list them like: Thing one." the first item is glued to
#: the introducer.
_LIST_CUE_SCAN_REGEX = re.compile(_LIST_CUE_BODY, re.IGNORECASE)

_ORDINAL_WORDS = (
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth",
    "ninth", "tenth",
)
_ORDINAL_TAIL_REGEX = re.compile(r"\b(?:%s)\b[.,:]?\s*$" % "|".join(_ORDINAL_WORDS), re.IGNORECASE)
_ORDINAL_HEAD_REGEX = re.compile(r"^(?:%s)\b[.,:]?\s*" % "|".join(_ORDINAL_WORDS), re.IGNORECASE)
#: Explicit numbering labels are dropped when the list is renumbered, because the
#: number carries what the label said ("step one: install" -> "1. install").
_NUMBER_LABEL_PREFIX_REGEX = re.compile(
    r"^(?:step|number|item|point|bullet)\s+(?:%s)\b\s*[.,:;-]?\s*" % "|".join(_ORDINAL_WORDS),
    re.IGNORECASE,
)

#: Items longer than this are prose, not list items.
_STRUCTURE_MAX_ITEM_WORDS = 25
#: Without an introducer the bar is higher: three or more short parallel sentences.
_STRUCTURE_MAX_ITEM_WORDS_UNCUED = 12
_STRUCTURE_MIN_UNCUED_ITEMS = 3
#: Leading list marker, preserved by the punctuation presets.
_LIST_MARKER_PREFIX_REGEX = re.compile(r"^(?:-|\d+\.)\s+")


#: A full stop, or a line break — a break only exists here because a pause or a
#: layout cue put it there, which makes it a sentence boundary too.
_SENTENCE_BOUNDARY_REGEX = re.compile(r"[.!?](?=\s)|\n+")


def _sentence_spans(text: str) -> list[tuple[int, int]]:
    """Character spans of the sentences in *text*, trailing '.' included."""
    spans = []
    start = 0
    for match in _SENTENCE_BOUNDARY_REGEX.finditer(text):
        if text[match.start()] == "\n":
            # The line break is the boundary, not part of either sentence.
            spans.append((start, match.start()))
            start = match.end()
            continue
        spans.append((start, match.end()))
        start = match.end()
        while start < len(text) and text[start].isspace():
            start += 1
    if start < len(text) and text[start:].strip():
        spans.append((start, len(text)))
    return [(s, e) for s, e in spans if text[s:e].strip()]


def _sentence_head(sentence: str) -> str:
    words = sentence.split()
    return words[0].lower().strip(".,:;!?") if words else ""


#: Head words too common to prove two sentences are parallel items. Without this
#: any two sentences starting with "I" look like a list, which turned a normal
#: sentence into a bullet in the first cut of this stage.
_PARALLEL_HEAD_STOPWORDS = frozenset((
    "i we you he she it they the a an this that these those there here then and "
    "but or so also now well okay ok"
).split())


def _items_are_parallel(first: str, other: str) -> bool:
    """True when *other* reads as the next item of the list *first* starts.

    Either both open with an ordinal ("First, ..." / "Second, ...") or they share
    a discriminating head word ("Thing one" / "Thing two").
    """
    if _ORDINAL_HEAD_REGEX.match(first) and _ORDINAL_HEAD_REGEX.match(other):
        return True
    head = _sentence_head(first)
    if not head or head in _PARALLEL_HEAD_STOPWORDS:
        return False
    return head == _sentence_head(other)


def _has_number_labels(items: list[str]) -> bool:
    return all(_NUMBER_LABEL_PREFIX_REGEX.match(item) for item in items)


def _sentences_from(text: str, start: int) -> list[tuple[int, int]]:
    """Absolute spans of the sentences beginning at offset *start*."""
    return [(start + s, start + e) for s, e in _sentence_spans(text[start:])]


def _parallel_run_from(text: str, start: int, max_words: int = _STRUCTURE_MAX_ITEM_WORDS):
    """The maximal parallel run of sentences from *start*, or ``None``.

    *start* may sit mid-sentence, which is what makes a cue like "list them
    like:" work: the first item is the text between the cue and the next full
    stop.
    """
    spans = _sentences_from(text, start)
    if len(spans) < 2:
        return None
    first = text[spans[0][0]:spans[0][1]]
    if len(first.split()) > max_words:
        return None
    run = [spans[0]]
    for span in spans[1:]:
        candidate = text[span[0]:span[1]]
        if len(candidate.split()) > max_words:
            break
        if not _items_are_parallel(first, candidate):
            break
        run.append(span)
    if len(run) < 2:
        return None
    items = [text[s:e].strip() for s, e in run]
    return run[0][0], run[-1][1], items, _has_number_labels(items)


def _find_list_region(text: str):
    """Locate a spoken list, or return ``None``.

    Two passes. First an introducer, which anchors the list exactly where it
    starts ("I can list them like: Thing one. Thing two."). Then, with no
    introducer, a run of ordinal-labelled items or of three or more short
    sentences sharing a head word ("Deploy alpha. Deploy beta. Deploy gamma.").
    Everything else is prose and is left alone.
    """
    cue = None
    for match in _LIST_CUE_SCAN_REGEX.finditer(text):
        cue = match                        # the last introducer wins
    if cue is not None:
        region = _parallel_run_from(text, cue.end())
        if region is not None:
            return region

    for start, _end in _sentence_spans(text):
        region = _parallel_run_from(text, start, max_words=_STRUCTURE_MAX_ITEM_WORDS_UNCUED)
        if region is None:
            continue
        items = region[2]
        labelled = any(
            _ORDINAL_TAIL_REGEX.search(item)
            or _ORDINAL_HEAD_REGEX.match(item)
            or _NUMBER_LABEL_PREFIX_REGEX.match(item)
            for item in items
        )
        if labelled or len(items) >= _STRUCTURE_MIN_UNCUED_ITEMS:
            return region
    return None


def _tidy_blocks(text: str, mode: str) -> str:
    """Remove whitespace the injected breaks left behind."""
    if mode != "blocks":
        return text
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text)


#: A marker the text may already carry when it reaches this stage. The on-device
#: formatter emits finished list markup when it was asked for lists, and the
#: structure stage then renders it again - which stacked a second bullet on top
#: ("- - Milk for the cake"). Strip the existing marker so the list is rendered
#: exactly once, whoever produced it. Requires trailing whitespace, so a real
#: hyphenated value like "-5 degrees" is left alone.
_EXISTING_LIST_MARKER_REGEX = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+")


def _render_items(items: list[str], mode: str, numbered: bool) -> str:
    lines = []
    for position, item in enumerate(items, start=1):
        body = _NUMBER_LABEL_PREFIX_REGEX.sub("", item, count=1) if numbered else item
        body = _EXISTING_LIST_MARKER_REGEX.sub("", body, count=1)
        body = body.strip()
        marker = f"{position}. " if numbered else "- "
        if mode == "blocks":
            # A bullet list reads better without per-item full stops.
            if body.endswith(".") and not body.endswith(".."):
                body = body[:-1]
            lines.append(f"{marker}{body}".rstrip())
        else:
            lines.append(f"{marker}{body}")
    if mode == "blocks":
        return "\n\n" + "\n".join(lines)
    return " " + " ".join(lines)


def _break_replacement(match: re.Match, mode: str) -> str:
    cue = match.group(0).lower()
    if "bullet" in cue:
        return "\n- " if mode == "blocks" else " - "
    if "paragraph" in cue:
        return "\n\n" if mode == "blocks" else " - "
    return "\n" if mode == "blocks" else " - "


def _strip_segment_sentinels(text: str, replacement: str = " ") -> str:
    """Replace boundary sentinels; never leave one in text that can be typed."""
    return text.replace(SEGMENT_SENTINEL, replacement).replace(SOFT_SEGMENT_SENTINEL, replacement)


_SENTINEL_RE = re.compile(f"[{SEGMENT_SENTINEL}{SOFT_SEGMENT_SENTINEL}]")
_FORCED_CHUNK_CAP_RE = re.compile(
    r"\x1f[ \t]*(Fill(?=[ \t]+up\b)|In(?=[ \t]+(?:the|a|an|my|our|your|their)\b))"
)

#: Ordinary words the ASR capitalises only because a chunk started there. Used
#: at a forced cut alone, so a name or title spelled this way elsewhere is kept.
#: A following comma ("Honestly, no") or capital ("In Rainbows") leaves it.
_CUT_ORDINARY_WORDS = (
    "Address|Antivirus|Basically|Better|Capitalization|Clean|Context|Crashed|"
    "Current|Distinctly|Double|Eventually|Everything|Figure|Formatting|Fully|"
    "General|Honestly|Horizontal|Integrated|Kind|Location|Looking|Maybe|Name|"
    "Obviously|On|Outside|Personal|Phone|Planning|Populate|Preferably|"
    "Preferred|Printing|Probably|Pulling|Questions|Quickly|Save|Seeing|Set|"
    "Shortcut|Showing|Size|Something|Sometimes|Starting|Stuff|Synced|Thing|"
    "Things|Timeout|Toggle|Trying|Turn|Underscore|Unless|Until|Using|Well|"
    "Whatever"
)
_CUT_ORDINARY_CAP_RE = re.compile(
    rf"(?<=[a-z,])([ \t]*\x1f[ \t]*)({_CUT_ORDINARY_WORDS})\b(?![,:]|[ \t]+[A-Z])"
)

#: Lowercase openers that are safe to capitalise. Command names ("git", "make",
#: "sudo") are deliberately absent.
_SENTENCE_OPENERS_RE = re.compile(
    r"^(yeah|yes|no|okay|ok|and|but|so|or|like|right|then|also|the|this|that|"
    r"these|those|we|you|it|they|he|she|can|could|would|should|what|why|how|"
    r"when|where|is|are|do|does|if|there|here|well|actually|maybe|just|please|"
    r"go(?= ahead\b))(?![\w./_-])"
)


def capitalize_opening(text: str) -> str:
    """Capitalise a dictation that the ASR started in lowercase.

    For the finished transcript only: a chunk may start mid-sentence.
    """
    return _SENTENCE_OPENERS_RE.sub(lambda m: m.group(1).capitalize(), text, count=1)


#: Punctuation that ends a sentence.
_TERMINAL_PUNCT_RE = re.compile(r"[.?!\u2026](?:[\"'\u201d\u2019)\]]+)?$")

#: Punctuation that opens a continuation, never ends a clause.
_CONTINUATION_PUNCT_RE = re.compile(r"[,;:]$")

#: Words that cannot end an English clause. A pause straight after one of these
#: is a disfluency *inside* a clause, not a paragraph boundary: a speaker who
#: says "I was going to the [pause] store" paused to breathe, not to start a
#: paragraph, and a reader who sees a blank line mid-sentence reads it as a bug.
#:
#: This is the answer to the plan's open question (docs/plan-structured-
#: formatting.md sec 12.4). The choice is deliberately *not* a larger millisecond
#: threshold: 250 ms of silence is the batcher's clean-silence cut and 700 ms is
#: no more a paragraph than 250 ms is when the pause lands mid-clause. What
#: separates the two cases is linguistic, not temporal, so the guard is too.
#: A spoken cue is not required either - the pause alone still marks a boundary,
#: it just has to be at a boundary-shaped position.
_CLAUSE_CONTINUATION_WORDS = frozenset((
    # articles, demonstratives, possessives
    "a an the this that these those my your his her its our their"
    # pronouns
    " i we you he she it they me us them him"
    # conjunctions and subordinators
    " and or but nor so than as if because though although while when where which who whom whose"
    # auxiliaries and copulas
    " is are was were am be been being do does did done have has had"
    " will would shall should can could may might must"
    # prepositions
    " to of in on at by for with from about into onto over under between during"
    # standalones that always continue
    " not no very just really quite also too well then there here"
).split())


def _pause_is_a_boundary(before: str) -> bool:
    """Does the text before a pause end a clause?

    True for a finished sentence or a content word, False when the pause splits
    a phrase - straight after a comma/semicolon/colon, after a function word, or
    with nothing before it at all.
    """
    stripped = before.rstrip()
    if not stripped:
        return False
    if _TERMINAL_PUNCT_RE.search(stripped):
        return True
    if _CONTINUATION_PUNCT_RE.search(stripped):
        return False
    last = stripped.rsplit(None, 1)[-1].strip(".,;:!?\"'()[]{}").lower()
    if not last:
        return False
    return last not in _CLAUSE_CONTINUATION_WORDS


def _normalize_forced_chunk_casing(text: str) -> str:
    """Repair known chunk-start capitals only inside an unfinished phrase.

    These words are deliberately absent from the global common-word casing
    list: a title/product named Fill or In keeps its spelling elsewhere. A
    forced cut after a function word, followed by a familiar continuation
    ("fill up", "in the"), supplies the extra evidence. Bare names stay intact.
    Keep the sentinel until the layout stage decides spaces versus line breaks.
    """
    def replace(match):
        before = text[:match.start()].rstrip()
        if not before or before.rsplit(None, 1)[-1].lower() not in _CLAUSE_CONTINUATION_WORDS:
            return match.group(0)
        word = match.group(1)
        return match.group(0)[:-len(word)] + word.lower()

    text = _FORCED_CHUNK_CAP_RE.sub(replace, text)
    return _CUT_ORDINARY_CAP_RE.sub(lambda m: m.group(1) + m.group(2).lower(), text)


def _effective_structure_mode(structure_mode: str | None) -> str:
    """The structure mode in force: the argument wins over the module global.

    One rule, one place: both the pause-sentinel stage and the sentence-boundary
    stage need it, and they must agree on which mode is active.
    """
    return _STRUCTURE_MODE if structure_mode is None else normalize_structure_mode(structure_mode)


def _resolve_segment_sentinels(text: str, structure_mode: str | None, is_intermediate: bool) -> str:
    """Turn microphone-pause sentinels into the layout the current mode asks for.

    With structure off (or for an intermediate live chunk) they become spaces, so
    the output is byte-identical to before this existed and no control character
    can reach the terminal. Only "blocks" turns a pause into a break, because a
    break is a newline and a newline is an Enter keypress.

    In "blocks", the *kind* of cut decides paragraph versus line break, but only
    when the pause sits at a clause boundary; a pause mid-clause joins with a
    space, exactly as `inline` would, because a blank line mid-sentence is a bug
    the reader can see. See :func:`_pause_is_a_boundary`.
    """
    if is_intermediate:
        return _strip_segment_sentinels(text)
    effective = _effective_structure_mode(structure_mode)
    if effective != "blocks":
        return _strip_segment_sentinels(text)

    def _replace(match: re.Match) -> str:
        # Prior sentinels are flattened first, or the token before this one
        # would still carry a control character and defeat the word check.
        before = _strip_segment_sentinels(text[:match.start()], " ")
        if not _pause_is_a_boundary(before):
            return " "
        return "\n\n" if match.group(0) == SEGMENT_SENTINEL else "\n"

    return _SENTINEL_RE.sub(_replace, text)


def process_structure_blocks(text: str, mode: str | None = None) -> str:
    """Render spoken enumerations as bullets and spoken layout cues as breaks.

    Pure and conservative: in "off" mode, or when no cue is recognised, the input
    is returned unchanged. "inline" never emits a newline (safe for typing);
    "blocks" emits real line breaks (clipboard/paste only).
    """
    effective = _STRUCTURE_MODE if mode is None else normalize_structure_mode(mode)
    if effective == "off" or not text:
        return text

    text = _SPOKEN_BREAK_REGEX.sub(lambda m: _break_replacement(m, effective), text)

    region = _find_list_region(text)
    if region is None:
        return _tidy_blocks(text, effective)
    start, end, items, numbered = region
    prefix = text[:start].rstrip()
    body = _render_items(items, effective, numbered)
    if not prefix:
        # A list that opens the utterance must not begin with a separator.
        body = body.lstrip()
    return _tidy_blocks(prefix + body + text[end:], effective)


# ---------------------------------------------------------------------------
# Cleanup modes: how much of the pass may change the words themselves
# ---------------------------------------------------------------------------
# The post-processor does two very different jobs, and they are worth separating:
#
#   * **removing noise** — hallucinations on silence ("Thank you." out of a 1 s
#     clip), filler ("uh"), stutters ("the the"), a clipped onset consonant
#     ("t needs" -> "needs"), trailing mutterings ("..., never mind").
#   * **resolving self-corrections** — the speaker changed their mind, so the
#     retracted words go: "Tuesday, no sorry, Wednesday" -> "Wednesday".
#
# "off" keeps every word, "artifacts" removes noise only, and "full" — the
# shipped default — also resolves corrections. Number/date formatting, the custom
# dictionary, casing, the punctuation preset and structured output are *not*
# gated here: they are separate settings, and they change how text looks rather
# than which words survive.
_CLEANUP_MODE = "artifacts"
_CLEANUP_MODES = ["off", "artifacts", "full"]
_CLEANUP_MODE_ALIASES = {
    "off": "off", "none": "off", "no": "off", "raw": "off", "verbatim": "off",
    "disabled": "off",
    "artifacts": "artifacts", "artifact": "artifacts", "noise": "artifacts",
    "safe": "artifacts", "cleanup": "artifacts", "light": "artifacts",
    "full": "full", "all": "full", "corrections": "full", "complete": "full",
    "heavy": "full",
}


def normalize_cleanup_mode(value) -> str:
    """Map a user value onto ``off``/``artifacts``/``full``.

    An unrecognised value means ``artifacts``, unlike the structure modes (where it
    means ``off``): this setting *defaults* to the shipped behaviour, so going
    quiet on a typo would look like the feature was broken instead of disabled.
    """
    if value is None:
        return "artifacts"
    return _CLEANUP_MODE_ALIASES.get(str(value).strip().lower().replace("-", "_"), "artifacts")


def set_cleanup_mode(mode) -> str:
    """Set the cleanup mode and return the canonical value."""
    global _CLEANUP_MODE
    _CLEANUP_MODE = normalize_cleanup_mode(mode)
    return _CLEANUP_MODE


def get_cleanup_mode() -> str:
    return _CLEANUP_MODE


_LANGUAGE = "en"


def normalize_language(value) -> str:
    """Canonical primary language subtag (``en-US`` -> ``en``)."""
    text = str(value or "en").strip().lower().replace("_", "-")
    return text.split("-", 1)[0] or "en"


def set_language(value) -> str:
    global _LANGUAGE
    _LANGUAGE = normalize_language(value)
    return _LANGUAGE


def get_language() -> str:
    return _LANGUAGE


def _removes_noise() -> bool:
    """False only in "off": may the pass delete anything at all."""
    return _CLEANUP_MODE != "off"


# ---------------------------------------------------------------------------
# Optional on-device formatter (the formatter design plan)
# ---------------------------------------------------------------------------
# Off by default, and `off` means byte-identical: this stage is a pure
# pass-through unless the user both enabled the formatter and left cleanup on.
# The settings live here rather than in t2 so the post-processor stays usable
# stand-alone and so nothing has to import t2 to render text.
_FORMATTER_ENABLED = False
_FORMATTER_MODEL: str | None = None
_FORMATTER_STYLE = "semi-formal"
_FORMATTER_CONTEXT = "general"
#: May this text carry real line breaks? True only when the delivery path can
#: take them (the clipboard): a newline is an Enter keypress in a focused window.
#: Published by t2 alongside the effective structure mode; the default fails
#: safe (typed) for anyone driving this module without a config layer.
_FORMATTER_ALLOW_BREAKS = False


def set_formatter_allow_breaks(allow: bool) -> bool:
    """Publish whether real line breaks are safe for the current output path."""
    global _FORMATTER_ALLOW_BREAKS
    _FORMATTER_ALLOW_BREAKS = bool(allow)
    return _FORMATTER_ALLOW_BREAKS


def set_formatter_settings(enabled=None, model=None, style=None, context=None) -> dict:
    """Publish the formatter settings from the config layer.

    ``None`` means "leave alone", and the canonical values live in
    :mod:`formatter` - this only stores them. Never raises.
    """
    global _FORMATTER_ENABLED, _FORMATTER_MODEL, _FORMATTER_STYLE, _FORMATTER_CONTEXT
    if enabled is not None:
        _FORMATTER_ENABLED = bool(enabled)
    if model is not None:
        _FORMATTER_MODEL = str(model).strip().lower() or None
    if style is not None:
        _FORMATTER_STYLE = str(style).strip().lower() or _FORMATTER_STYLE
    if context is not None:
        _FORMATTER_CONTEXT = str(context).strip().lower() or _FORMATTER_CONTEXT
    return get_formatter_settings()


def get_formatter_settings() -> dict:
    return {
        "enabled": _FORMATTER_ENABLED,
        "model": _FORMATTER_MODEL,
        "style": _FORMATTER_STYLE,
        "context": _FORMATTER_CONTEXT,
    }


# ---------------------------------------------------------------------------
# The single config-mirror entry point
# ---------------------------------------------------------------------------
# ``t2`` owns config I/O and keeps a live copy of every user setting; this
# module keeps its own runtime copy of the ones that shape cleaning. Those
# copies used to be republished by hand from eleven scattered sites in ``t2``,
# and the two whole-snapshot paths (config load and reset to defaults) had
# drifted apart - one published the dictionary, the other did not - which is
# the divergence class behind bug A6. ``apply_settings_from_config`` is now the
# one place that publishes the snapshot, and both ``t2`` paths call it once.
#
# ``CONFIG_MIRRORED_SETTERS`` is the checklist the config-sync guard test drives.
# Each entry names a real setter this module exposes. Adding a setting here
# without teaching ``apply_settings_from_config`` to publish it fails that test,
# instead of the setting silently reaching only one of the two ``t2`` paths.
CONFIG_MIRRORED_SETTERS = (
    ("language", set_language),
    ("number_mode", set_number_digits_mode),
    ("serial_collapse", set_serial_collapse),
    ("spell_command", set_spell_command),
    ("punctuation_mode", set_punctuation_mode),
    ("structure_mode", set_structure_mode),
    ("cleanup_mode", set_cleanup_mode),
    ("formatter_settings", set_formatter_settings),
    # The config file's inline dictionary is a *layer* of the merged dictionary,
    # not a replacement for it: publishing it through ``set_custom_dictionary``
    # marked the files as already loaded, so a config with a `dictionary:` block
    # silently dropped the shipped and personal dictionaries.
    ("custom_dictionary", set_inline_dictionary),
    ("contextual_rules", set_contextual_rules),
)


def apply_settings_from_config(
    *,
    language=None,
    number_mode=None,
    serial_collapse=None,
    spell_command=None,
    punctuation_mode=None,
    structure_mode=None,
    cleanup_mode=None,
    formatter_enabled=None,
    formatter_model=None,
    formatter_style=None,
    formatter_context=None,
    allow_breaks=None,
    dictionary=None,
    dictionary_file=None,
    contextual_rules=None,
) -> None:
    """Publish a whole settings snapshot from the config layer, once.

    ``t2`` reads its config file, resolves every value (including the effective
    structure mode, which downgrades ``blocks`` for typed output) and hands the
    result here. This function never reads the config file and never saves; it
    only updates this module's runtime copies. That keeps config I/O in one
    layer and keeps the load and reset paths publishing the same set.

    ``None`` means "leave the current value alone", matching
    :func:`set_formatter_settings`. The custom dictionary is the one setting the
    reset path deliberately omits, so ``dictionary=None`` (and
    ``dictionary_file=None``) leaves it untouched rather than clearing it.
    """
    if language is not None:
        set_language(language)
    if number_mode is not None:
        set_number_digits_mode(number_mode)
    if serial_collapse is not None:
        set_serial_collapse(serial_collapse)
    if spell_command is not None:
        set_spell_command(spell_command)
    if punctuation_mode is not None:
        set_punctuation_mode(punctuation_mode)
    if structure_mode is not None:
        set_structure_mode(structure_mode)
    if allow_breaks is not None:
        set_formatter_allow_breaks(allow_breaks)
    if cleanup_mode is not None:
        set_cleanup_mode(cleanup_mode)
    if any(v is not None for v in (
            formatter_enabled, formatter_model, formatter_style, formatter_context)):
        set_formatter_settings(
            enabled=formatter_enabled,
            model=formatter_model,
            style=formatter_style,
            context=formatter_context,
        )
    # An external dictionary file carries both the mapping and its contextual
    # rules; the inline dictionary is mapping-only, so it takes the rules that
    # came alongside it (if any).
    if dictionary_file:
        load_custom_dictionary_from_file(dictionary_file)
    elif isinstance(dictionary, dict) and dictionary:
        # A layer, not a replacement: the shipped and personal dictionary files
        # must still load, and they are merged with this one on first use.
        set_inline_dictionary(dictionary)
        if contextual_rules:
            set_contextual_rules(contextual_rules)
    elif contextual_rules:
        set_contextual_rules(contextual_rules)


def formatter_is_active() -> bool:
    """Whether the formatter is allowed to run *at all* for these settings.

    Two hard gates, neither of which is a preference:

    * ``formatter: off`` is the default, and off must be byte-identical to a
      build without this feature.
    * ``cleanup_mode: off`` promises that nothing is deleted, and the formatter's
      entire contract is deleting fillers, false starts and retracted words.
      Running it there would break that promise outright. This is the same gate
      ``formatter.may_run()`` applies; docs/cleanup_modes.md sec 4 states it for
      the SLM pass and this is the same bargain.
    """
    if not _FORMATTER_ENABLED:
        return False
    import formatter  # noqa: PLC0415 - lazy import keeps formatter optional
    return formatter.may_run(_CLEANUP_MODE)


def _apply_formatter(text: str, structure_mode: str | None = None) -> str:
    """Run the optional on-device formatter, or return ``text`` untouched.

    Every failure mode returns the input. The formatter may fail; dictation may
    not. Nothing here raises, and nothing here logs transcript content.
    """
    if not formatter_is_active() or not text.strip():
        return text
    try:
        from formatter import format_text, structure_for_mode
    except Exception:
        return text
    try:
        # The same resolution `_resolve_segment_sentinels` uses: an explicit
        # argument wins, otherwise the published (already downgraded) mode.
        effective = _STRUCTURE_MODE if structure_mode is None else normalize_structure_mode(structure_mode)
        # The one request that asks for a layout: `[Context: email]` means
        # greeting / body / sign-off as separate blocks, so its line breaks are
        # accepted where they are harmless (clipboard). Typed output keeps the
        # flat paragraph, because a newline would press Enter in the focused
        # window - the same rule that downgrades `blocks` for typing.
        return format_text(
            text,
            style=_FORMATTER_STYLE,
            structure=structure_for_mode(effective),
            context=_FORMATTER_CONTEXT,
            model=_FORMATTER_MODEL,
            allow_breaks=_FORMATTER_ALLOW_BREAKS and _FORMATTER_CONTEXT == "email",
        )
    except Exception:
        return text


def _resolves_corrections() -> bool:
    """True only in "full": may the pass rewrite what the speaker retracted."""
    return _CLEANUP_MODE == "full"


#: A digit run butted straight against an am/pm marker, e.g. "7pm", "12:30am".
#: The leading ``\b`` matters: without it, a code like "A4pm" would be split too.
_CLOCK_AMPM_REGEX = re.compile(r"\b(\d{1,2})(am|pm)\b", re.IGNORECASE)


def normalize_clock_spacing(text: str) -> str:
    """Put a space between a clock digit and its ``am``/``pm`` marker.

    The app's own number conversion already writes ``5 PM`` (there is a test
    pinning exactly that), and nothing in ``src/`` ever emitted ``7pm`` until the
    on-device formatter did. Rather than leave the same app writing the same time
    two ways, the compact form is normalised to the spaced one.

    Only the spacing is touched - the model's ``pm`` stays lowercase, which is
    what the reference output has anyway.
    """
    if not text:
        return text
    return _CLOCK_AMPM_REGEX.sub(r"\1 \2", text)


def _clean_speech_transcription_impl(
    text: str,
    skip_slm: bool = False,
    punctuation_mode: str | None = None,
    is_intermediate: bool = False,
    structure_mode: str | None = None,
    language: str | None = None,
    clear_speech: bool = False,
) -> str:
    """
    Cleans raw speech transcription text of ASR artifacts, false sentence breaks,
    repeated stutters, verbal self-corrections, and trailing hallucinations.

    ``cleanup_mode`` decides how much of that is allowed to change the words: see
    the mode block above ("off" keeps everything, "artifacts" removes noise,
    "full" also resolves self-corrections).
    """
    if not text:
        return ""

    # First use: auto-detect and load the dictionary now rather than at import.
    _auto_load_dictionary_if_needed()

    eff_language = normalize_language(language if language is not None else _LANGUAGE)
    english = eff_language == "en"

    # 0. Microphone-pause boundaries from the micro-batcher, resolved before any
    #    other rule sees the text (a pause is the strongest boundary cue we have).
    has_forced_boundary = SOFT_SEGMENT_SENTINEL in text
    if SEGMENT_SENTINEL in text or has_forced_boundary:
        if english and has_forced_boundary:
            text = _normalize_forced_chunk_casing(text)
        text = _resolve_segment_sentinels(text, structure_mode, is_intermediate)

    # Hot-reload dictionary if files were modified on disk (~1 us check)
    _check_and_reload_dictionary_if_changed()

    cleaned = text
    cleaned_lower = text.lower()

    # 0. Verbal self-corrections ("Tuesday, no sorry, Wednesday" -> "Wednesday").
    #    "full" only: dropping retracted words is a rewrite of what was said, so
    #    "artifacts" leaves it verbatim.
    if english and _resolves_corrections():
        new_cleaned = process_verbal_retractions(cleaned, cleaned_lower)
        if new_cleaned is not cleaned:
            cleaned = new_cleaned
            cleaned_lower = cleaned.lower()

    # 0a. Hesitation filler ("uh", "um") is noise, not a correction.
    if english and _removes_noise() and ("um" in cleaned_lower or "uh" in cleaned_lower or "ah" in cleaned_lower or
        " er" in cleaned_lower or "er " in cleaned_lower or cleaned_lower.startswith("er") or cleaned_lower.endswith("er")):
        if FILLER_WORDS_REGEX.search(cleaned):
            cleaned = FENCED_FILLER_REGEX.sub(r"\1 ", cleaned)
            cleaned = FILLER_WORDS_REGEX.sub(" ", cleaned)
            cleaned_lower = cleaned.lower()

    # 0b. Recover the "AI" acronym from common ASR mis-hearings ("a eyes" -> "AI").
    #     Gated like its neighbours: it deletes the "a", so "off" must leave the
    #     words exactly as they were spoken.
    if english and _removes_noise() and "eyes" in cleaned_lower:
        cleaned = AI_MISHEARINGS_REGEX.sub("AI", cleaned)
        cleaned_lower = cleaned.lower()

    # 0c. Scrub stray microphone click / onset consonant clipping before words ("t needs" -> "needs")
    if english and _removes_noise() and (cleaned_lower.startswith("t ") or cleaned_lower.startswith("'t ")):
        cleaned = LEADING_STRAY_T_REGEX.sub(r"\1", cleaned)
        cleaned_lower = cleaned.lower()

    if english and _removes_noise() and "get t" in cleaned_lower:
        cleaned = SPOKEN_TEA_REGEX.sub(r"\1 tea", cleaned)
        cleaned_lower = cleaned.lower()

    # 0. Optional vLLM / SLM rewrite pass. Its contract is retraction + filler
    #    removal, so it belongs to "full": no mode may rewrite words otherwise.
    if english and not skip_slm and _resolves_corrections() and os.environ.get("VT_ENABLE_SLM", "0") == "1":
        # Imported here, not at module scope: the SLM client is the only HTTP
        # client in this package, and post_processor must stay import-safe
        # offline (tests/shared/test_offline_import.py).
        from slm_client import process_slm_llm_rewrite
        cleaned = process_slm_llm_rewrite(cleaned)
        cleaned_lower = cleaned.lower()

    # 1. Hallucination and trailing muttering stripping
    if english and _removes_noise() and ("watching" in cleaned_lower or "subtitles" in cleaned_lower or "subscribe" in cleaned_lower or "==" in cleaned_lower):
        for pat in HALLUCINATION_PATTERNS:
            cleaned = pat.sub("", cleaned)
        cleaned_lower = cleaned.lower()

    if english and _removes_noise() and ("oop" in cleaned_lower or "whoop" in cleaned_lower or "never" in cleaned_lower):
        if cleaned_lower.rstrip(" .?!,;:").endswith(("oops", "whoops", "oopsy", "whoopsy", "oop", "opps", "nevermind", "never mind")):
            def _drop_muttering(m):
                # A real sentence end stays ("deploy. never mind" -> "deploy."); a
                # dangling comma or semicolon must not, or the text ends up as
                # "cancel the deploy,." once terminal punctuation is added.
                kept = m.group(1)
                return " " if kept in ",;:" else kept

            while True:
                new_cleaned = TRAILING_MUTTERINGS_REGEX.sub(_drop_muttering, cleaned)
                if new_cleaned == cleaned:
                    break
                cleaned = new_cleaned
            cleaned = STANDALONE_MUTTERINGS_REGEX.sub("", cleaned)
            cleaned_lower = cleaned.lower()

    if english and _removes_noise() and len(cleaned) <= 40:
        stripped_h = cleaned.strip(" .?!").lower()
        # "Thank you." is also a thing people say: the reply-like ones survive
        # when the audio was clearly somebody speaking.
        if stripped_h in ("subtitles", "shh", "shhh", "ptl") or (
                not clear_speech and stripped_h in ("you", "bye", "thank you", "thanks")):
            return ""

    # If the text was reduced to only punctuation / whitespace, return empty
    if not cleaned.strip(".,!?;: \t\n\r"):
        return ""

    # 2 & 3. Deduplicate repeated words across punctuation & direct filler stutters
    has_punct_cand, has_direct = _check_stutters(cleaned_lower) if (english and _removes_noise()) else (False, False)
    if has_punct_cand and any(p in cleaned for p in ".-"):
        cleaned = STUTTER_PUNCT_REGEX.sub(_collapse_stutter_punct, cleaned)
    if has_direct:
        cleaned = STUTTER_DIRECT_REGEX.sub(r"\1", cleaned)
    if english and _removes_noise() and "to" in cleaned_lower and ("into" in cleaned_lower or "onto" in cleaned_lower or "in to" in cleaned_lower or "on to" in cleaned_lower):
        cleaned = PREPOSITION_COMPOUND_STUTTER_REGEX.sub(lambda m: "into" if "into" in m.group(0).lower() else "onto", cleaned)

    # 4-9. Sentence boundary & clause linking fixes
    if any(p in cleaned for p in ".?!"):
        cleaned = PERIOD_NO_SPACE_REGEX.sub(_normalize_period_no_space, cleaned)

    if english and MID_SENTENCE_BOUNDARY_REGEX.search(cleaned):
        has_period = "." in cleaned

        # 4. Fix isolated single-word discourse markers (e.g. "So. I am" -> "So, I am", "Yeah. Revert" -> "Yeah, revert")
        if has_period and DISCOURSE_STARTERS_REGEX.search(cleaned):
            def _fix_discourse(m):
                prefix = m.group(1)
                word = m.group(2)
                next_char = _preserve_i_casing(m.group(3), m.string, m.end())
                return f"{prefix}{word}, {next_char}"
            cleaned = DISCOURSE_STARTERS_REGEX.sub(_fix_discourse, cleaned)

        # 5. Dangling prepositions & determiners before period (e.g. "put a. period" -> "put a period")
        if DANGLING_WORDS_REGEX.search(cleaned):
            def _fix_dangling(m):
                w1 = m.group(1)
                # "Turn it on. The light" keeps its stop: a capital follows a
                # word that a sentence can end on.
                if m.group(2).isupper() and w1.lower() not in NEVER_ENDS_SENTENCE:
                    return m.group(0)
                next_char = _preserve_i_casing(m.group(2), m.string, m.end())
                return f"{w1} {next_char}"
            cleaned = DANGLING_WORDS_REGEX.sub(_fix_dangling, cleaned)

        if has_period:
            # 6. Incomplete linking verbs followed by lowercase continuation (e.g. "thing was. something")
            if LINKING_VERB_LOWER_REGEX.search(cleaned):
                cleaned = LINKING_VERB_LOWER_REGEX.sub(r"\1 \2", cleaned)

            # 7. Coordinating conjunctions after period (e.g. "commit. and force push" -> "commit, and force push")
            if ("and" in cleaned_lower or "or" in cleaned_lower or "but" in cleaned_lower or
                "so" in cleaned_lower or "yet" in cleaned_lower or "nor" in cleaned_lower):
                cleaned = COORD_CONJUNCTIONS_REGEX.sub(lambda m: f", {m.group(1).lower()}", cleaned)

            # 8. Subordinating conjunctions after period (e.g. ". because", ". which")
            if ("because" in cleaned_lower or "which" in cleaned_lower or "that" in cleaned_lower or
                "though" in cleaned_lower or "although" in cleaned_lower):
                cleaned = SUBORD_CONJUNCTIONS_REGEX.sub(lambda m: f" {m.group(1).lower()}", cleaned)

            # 9. General lowercase continuation after period (e.g. ". something" -> " something").
            #    Skipped when a spoken layout is in force: this deletes the period,
            #    and the structure stage (15) needs the sentence boundaries to see
            #    the items a lowercase cue marks ("bullet point milk. bullet point eggs.").
            if _effective_structure_mode(structure_mode) == "off" and LOWERCASE_AFTER_PERIOD_REGEX.search(cleaned):
                cleaned = LOWERCASE_AFTER_PERIOD_REGEX.sub(r" \1", cleaned)

    # 10. Clean up duplicate punctuation and normalize spacing
    if ",," in cleaned:
        cleaned = COMMA_DUP_REGEX.sub(",", cleaned)
    if "," in cleaned:
        cleaned = PUNCT_COMMA_REGEX.sub(r"\1 ", cleaned)
        if " ," in cleaned:
            cleaned = SPACE_BEFORE_COMMA_REGEX.sub(",", cleaned)
        cleaned = COMMA_NO_SPACE_REGEX.sub(r", \1", cleaned)
    if "  " in cleaned:
        cleaned = MULTI_SPACE_REGEX.sub(" ", cleaned)

    # 10b. Convert spoken number words to digits ("twenty five" -> "25", phone digit strings, ...)
    _num_mode = _effective_number_mode()
    if english:
        cleaned = convert_number_words_to_digits(cleaned, cleaned_lower, mode=_num_mode)

    # 10c. Spell out ordinal digits & small standalone cardinals ("the 5th item" -> "the fifth item")
    if english:
        cleaned = expand_digits_to_words(cleaned, mode=_num_mode)

    # 10d. Normalize spoken dates so the day is always an ordinal numeral ("October twentieth" -> "October 20th")
    if english:
        cleaned = format_dates(cleaned, mode=_num_mode)

    # 11. Normalize standalone I and contractions
    if english and "i" in cleaned:
        if " i " in cleaned or cleaned.startswith("i ") or cleaned.endswith(" i") or STANDALONE_I_REGEX.search(cleaned):
            cleaned = STANDALONE_I_REGEX.sub("I", cleaned)
        if "i'" in cleaned:
            cleaned = CONTRACTION_I_REGEX.sub(r"I\1", cleaned)

    # 12. Normalize mid-sentence random capitalizations
    if english:
        cleaned = normalize_mid_sentence_casing(cleaned)

    # 13c. Apply legacy homophone repair patterns if configured
    if HOMOPHONE_REPAIR_PATTERNS:
        for pat, repl in HOMOPHONE_REPAIR_PATTERNS:
            cleaned = pat.sub(repl, cleaned)

    # 13d. Apply context-aware word/phrase disambiguation rules
    if _CONTEXTUAL_RULES:
        _dict_debug = logger.isEnabledFor(logging.DEBUG)
        for rule in _CONTEXTUAL_RULES:
            _before = cleaned
            cleaned = rule.apply(cleaned)
            if _dict_debug and cleaned != _before:
                logger.debug("contextual rule %r -> (%r, %r)", rule.target, _before, cleaned)

    # 13e. Apply custom vocabulary / phrase dictionary substitutions (~5 us)
    if _CUSTOM_DICT_REPLACER is not None:
        _before = cleaned
        cleaned = _CUSTOM_DICT_REPLACER(cleaned)
        if cleaned != _before and logger.isEnabledFor(logging.DEBUG):
            logger.debug("dictionary -> (%r, %r)", _before, cleaned)

    # 13f. Clean spoken Unix file paths and subnet notation
    if english and ("slash" in cleaned_lower or " dot " in cleaned_lower):
        cleaned = clean_spoken_paths(cleaned)

    # 13g. Process verbal spell commands ("spell C A T" -> "CAT")
    if english:
        cleaned = process_spell_commands(cleaned)

    # 13h. Process serial numbers, model codes, and NATO phonetic strings ("X K 9 4 J" -> "XK94J")
    if english:
        cleaned = process_serial_numbers(cleaned)

    # 13h2. Process spoken dashes in model codes and hostnames ("LAP dash V" -> "LAP-V")
    if english and ("dash" in cleaned_lower or "hyphen" in cleaned_lower):
        cleaned = process_spoken_dashes(cleaned)

    # 13i. Convert spoken quotation marks ("he said quote hello unquote" -> 'he said "hello"')
    if english:
        cleaned = process_spoken_quotes(cleaned)

    cleaned = cleaned.strip()
    if not cleaned or not cleaned.strip(".,!?;: \t\n\r"):
        return ""

    # 14. Ensure complete statement utterances end with terminal punctuation
    eff_punc_mode = (punctuation_mode or _PUNCTUATION_MODE or "full").strip().lower().replace("-", "_")
    if not is_intermediate and eff_punc_mode in ("default", "full", "standard"):
        if not cleaned.endswith((".", "!", "?", ":")):
            # Do not append a trailing period to bare serial numbers or codes (e.g. "ABC123", "serial number XK94J")
            if not _BARE_SERIAL_OR_TRIGGER_REGEX.match(cleaned):
                if len(cleaned.split(None, 3)) >= 3:
                    cleaned += "."

    # 14b. Optional on-device formatter (the formatter design plan).
    #      Placed last among the deterministic stages so the model sees finished
    #      text and never has to guess at what a regex already handles; the
    #      structure stage below still owns layout and the punctuation preset
    #      still owns punctuation, so the formatter cannot fight either - and if
    #      it emits list markup while the user asked for prose, the output is
    #      rejected rather than silently rewritten (guardrail 3b in formatter.py).
    if not is_intermediate:
        cleaned = _apply_formatter(cleaned, structure_mode=structure_mode)

    # 14c. Keep clock times spaced the way this app already writes them.
    #      `convert_number_words_to_digits` emits "5 PM" (pinned by a test), and
    #      nothing in src/ produced the compact form until the on-device formatter
    #      did - so without this the same app writes the same time two ways. Has to
    #      sit *after* the formatter, or it never sees what the model produced;
    #      it is unconditional so the formatter-off path is covered too. Not gated
    #      by cleanup_mode: this is how text *looks*, not which words survive.
    if english:
        cleaned = normalize_clock_spacing(cleaned)

    # 15. Structured output: spoken lists become bullets, spoken layout cues
    #     become breaks. Runs before the punctuation preset, which preserves
    #     the markers (see _strip_punctuation).
    if not is_intermediate:
        cleaned = process_structure_blocks(cleaned, mode=structure_mode)

    # 16. Apply punctuation mode formatting (if not intermediate chunk)
    if not is_intermediate:
        cleaned = apply_punctuation_mode(cleaned, mode=punctuation_mode)

    return cleaned


def clean_speech_transcription(
    text: str,
    skip_slm: bool = False,
    punctuation_mode: str | None = None,
    is_intermediate: bool = False,
    structure_mode: str | None = None,
    cleanup_mode: str | None = None,
    language: str | None = None,
    clear_speech: bool = False,
) -> str:
    """Clean a transcript with a per-call cleanup mode without leaking state."""
    global _CLEANUP_MODE
    previous_cleanup = _CLEANUP_MODE
    if cleanup_mode is not None:
        _CLEANUP_MODE = normalize_cleanup_mode(cleanup_mode)
    try:
        return _clean_speech_transcription_impl(
            text,
            skip_slm=skip_slm,
            punctuation_mode=punctuation_mode,
            is_intermediate=is_intermediate,
            structure_mode=structure_mode,
            language=language,
            clear_speech=clear_speech,
        )
    finally:
        _CLEANUP_MODE = previous_cleanup
