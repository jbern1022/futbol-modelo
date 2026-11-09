"""Name matching for scripts/backfill_gk_saves.py: the API gives "M. Weiss", the DB "Max Weiß"."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from backfill_gk_saves import match_name, norm  # noqa: E402


def test_sharp_s_folds_to_ss_in_both_directions():
    assert norm("Max Weiß") == norm("Max Weiss") == ["max", "weiss"]
    assert norm("Weiß") == norm("WEISS")


def test_api_name_matches_the_db_row_with_a_sharp_s():
    assert match_name("Max Weiss", [(1, "Max Weiß"), (2, "Aaron Ramsdale")]) == 1
    assert match_name("M. Weiss", [(1, "Max Weiß"), (2, "Aaron Ramsdale")]) == 1


def test_accents_and_compound_surnames_still_match_and_ambiguity_still_refuses():
    assert match_name("D. de Gea", [(1, "David de Gea Quintana"), (2, "Harry Maguire")]) == 1
    assert match_name("Alisson", [(1, "Alisson Becker")]) == 1
    assert match_name("J. Smith", [(1, "John Smith"), (2, "Jack Smith")]) is None


def test_unrelated_players_do_not_match():
    assert match_name("Max Weiss", [(1, "Max Weber")]) is None
