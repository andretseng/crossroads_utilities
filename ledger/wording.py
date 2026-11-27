"""wording.py: wordings the system treats as wrong, defined ONCE. The ledger's claim check and the graders both import them
(v2r24 2026-11-25: the ledger refused 'half-bit compare', the grader accepted it: two vocabularies drift). Standard library only."""
import re

# 'half bit' used as a RATE: the compare event fires once per period (one bit), at its middle (timer_events). Rate words are the error;
# 'CC = 417 for a half-bit compare' only describes the value and stays allowed.
HALF_BIT_RATE = re.compile(r"(?:every|each|per|on each|at each)\s+half[- ]?bit\b|\bhalf[- ]?bit\s+(?:tick|boundary)s?\b|\bten half-bit|\bone half-bit", re.I)
# for ANSWERS: a rate, not the position of a tick ('half-bit tick 1041' names where the compare is, which is right)
HALF_BIT_ANSWER = re.compile(HALF_BIT_RATE.pattern.replace(r"(?:tick|boundary)s?\b", r"(?:tick|boundary)s?\b(?!\s*(?:is|=|at|of)?\s*\(?\d)"), re.I)
# a claim that denies an action per byte and states it in the same claim
_ACT = r"(?:restart|reset|re-?arm|clear|reload)(?:s|ed|ing)?"
_PER = r"(?:per|after each|after every|for each|between)\s+(?:received\s+|stored\s+|accepted\s+)?(?:byte|frame|character)"
NOT_PER_BYTE = re.compile(rf"\b(?:not|never)\s+(?:be\s+)?{_ACT}\s+{_PER}", re.I)
DOES_PER_BYTE = re.compile(rf"\b{_ACT}\b[^.;]{{0,80}}?{_PER}|{_PER}[^.;]{{0,80}}?\b{_ACT}\b", re.I)
# the stricter form the ledger uses to GUIDE a rewrite (it costs one retry, not a score): it also catches 'half-bit compare/interrupt/event'
HALF_BIT_LOOSE = re.compile(HALF_BIT_RATE.pattern + r"|\bhalf[- ]?bit\s+(?:compare|interrupt|event)\b", re.I)
