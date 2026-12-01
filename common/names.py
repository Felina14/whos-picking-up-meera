"""Deterministic normalisers for what speech-to-text does to names and classes. No model, no fuzziness.

Added after the held-out stress run: the voice test showed Nova Sonic
turning "class 2B" into "two b" and the tools then failing to find the child, so the parent was never
alerted. These make the SAME child match however the class or spelled name was transcribed. They never
make two different names match.

    norm_class("two b") == norm_class("II B") == norm_class("second B") == norm_class("class 2b") == "2B"
    norm_name("M E E R A") == norm_name("M, E, E, R, A") == norm_name("Meera") == "meera"
"""
import re

_NUM = {}
for n, words in {
    1: "one first i 1st", 2: "two second ii 2nd", 3: "three third iii 3rd", 4: "four fourth iv 4th",
    5: "five fifth v 5th", 6: "six sixth vi 6th", 7: "seven seventh vii 7th", 8: "eight eighth viii 8th",
    9: "nine ninth ix 9th", 10: "ten tenth x 10th", 11: "eleven eleventh xi 11th", 12: "twelve twelfth xii 12th",
}.items():
    for w in words.split():
        _NUM[w] = n
    _NUM[str(n)] = n
# how speech-to-text writes "2" in "class two B", plus Hindi and Tamil number words (class field only)
for w, n in {"to": 2, "too": 2, "tu": 2, "do": 2, "doh": 2, "ek": 1, "teen": 3, "char": 4, "chaar": 4,
             "paanch": 5, "onnu": 1, "rendu": 2, "moonu": 3, "naalu": 4, "anju": 5}.items():
    _NUM.setdefault(w, n)

# section letters as speech-to-text may write them
_LETTER = {"a": "A", "ay": "A", "eh": "A", "b": "B", "bee": "B", "be": "B", "c": "C", "see": "C", "cee": "C",
           "sea": "C", "d": "D", "dee": "D", "e": "E", "f": "F", "ef": "F"}
_FILLER = {"class", "grade", "std", "standard", "section", "sec", "in", "the", "of", "is", "she's", "he's",
           "she", "he", "my", "her", "his", "child", "kid", "and"}
_NUM_WORDS = sorted(_NUM, key=len, reverse=True)


def norm_class(s):
    """'two b' / '2 b' / 'II B' / 'class 2b' / 'second B' / 'twob' -> '2B'. Unparseable -> cleaned text."""
    raw = (s or "").lower()
    toks = [t for t in re.split(r"[^a-z0-9']+", raw) if t and t not in _FILLER]
    if not toks:
        return ""
    joined = "".join(toks)
    m = re.fullmatch(r"(\d{1,2})([a-f])", joined)            # 2b, 2-b, 2 b
    if m and int(m.group(1)) in _NUM.values():
        return f"{int(m.group(1))}{m.group(2).upper()}"
    if len(toks) == 2 and toks[0] in _NUM and toks[1] in _LETTER:   # two b, II B, second bee
        return f"{_NUM[toks[0]]}{_LETTER[toks[1]]}"
    if len(toks) == 1:                                          # twob, secondb, iib
        for w in _NUM_WORDS:
            rest = toks[0][len(w):]
            if toks[0].startswith(w) and rest in _LETTER:
                return f"{_NUM[w]}{_LETTER[rest]}"
    return re.sub(r"[^a-z0-9]", "", raw).upper()


def norm_name(s):
    """Exact match after normalising: lowercase, spaces and punctuation stripped, spelled letters joined.
    'M E E R A', 'M-E-E-R-A', 'm, e, e, r, a', 'Meera' -> 'meera'. 'Mira' stays 'mira' (no fuzzy match)."""
    t = (s or "").lower()
    # "M double E R A" / "double-e" -> "meera": callers in India often spell repeated letters this way
    t = re.sub(r"\b(?:double|dubble|dabal)[\s,.-]*([a-z])\b", lambda m: m.group(1) * 2, t)
    t = re.sub(r"\b(?:triple)[\s,.-]*([a-z])\b", lambda m: m.group(1) * 3, t)
    return re.sub(r"[^a-z]", "", t)
