"""How speech-to-text writes spelled names and classes on a voice call (offline, no AWS)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from common.names import norm_class, norm_name  # noqa: E402


def test_spelled_names():
    for s in ["M, E, E, R, A", "m e e r a", "M. E. E. R. A.", "M-E-E-R-A", "M double E R A", "m, double e, r, a", "Meera"]:
        assert norm_name(s) == "meera", s


def test_no_fuzzy_match():
    assert norm_name("Mira") != norm_name("Meera")
    assert norm_name("lakshmi mirazama") != "meera"


def test_spoken_classes():
    for s in ["two b", "2 B", "class two B", "II B", "second B", "to be", "two bee", "2-B", "do B", "rendu B", "class 2b"]:
        assert norm_class(s) == "2B", s
    assert norm_class("1C") == "1C" and norm_class("one see") == "1C" and norm_class("four a") == "4A"
