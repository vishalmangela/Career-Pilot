"""Claim checker: what counts as a supported personal claim. Pure functions, no services."""

from __future__ import annotations

import pytest
from cp_docs.claims import PFact, check_claim, check_personal_claims, honours_in, strip_unsupported

pytestmark = pytest.mark.evidence("local")

FACTS = [
    PFact(id="f1", fact_type="achievement", title="Cost", statement="Reduced cloud spend by 38% through rightsizing in 2023."),
    PFact(id="f2", fact_type="achievement", title="Award", statement="Won the Global Delivery Excellence award in 2022."),
    PFact(id="f3", fact_type="skill", title="Microsoft Azure", statement="Microsoft Azure", value={"skill_key": "azure"}),
]


def test_named_award_needs_a_fact_that_names_it():
    # 2023 appears in another fact: a true year must not carry an invented award
    invented = "I won the Global CIO of the Year award in 2023."
    report = check_personal_claims(invented, FACTS)
    assert not report.ok and "Global CIO of the Year" in report.problems[0].unsupported
    real = "I won the Global Delivery Excellence award in 2022."
    assert check_personal_claims(real, FACTS).ok
    text, removed = strip_unsupported(f"{invented} {real} A good design separates availability from recovery.", FACTS)
    assert [p.text for p in removed] == [invented] and "Global Delivery Excellence" in text and "A good design" in text


def test_award_in_a_resume_bullet_is_checked_against_the_linked_fact():
    assert check_claim("Won the Global Delivery Excellence award in 2022.", [FACTS[1]]) is None
    wrong = check_claim("Won the Global CIO of the Year award in 2022.", [FACTS[1]])
    assert wrong is not None and "Global CIO of the Year" in wrong.unsupported
    assert check_claim("Named Global CIO of the Year.", []) is not None


@pytest.mark.parametrize("text", [
    "I won executive sponsorship for the programme and delivered it.",  # no named distinction
    "I moved the platform to Microsoft Azure and was recognised for it.",  # the name is a verified skill
    "A well-run review is named for its outcome, not for the person who caused it.",  # not a personal claim
])
def test_ordinary_sentences_are_not_treated_as_awards(text):
    assert check_personal_claims(text, FACTS).ok, honours_in(text)


OLD = "Managed 24x7 cloud support for 40 customers on Azure, and supported the ITIL audit."


@pytest.mark.parametrize(("new", "ok"), [
    ("I managed 24x7 cloud support for 40 customers on Azure, and also supported the ITIL audit.", True),
    ("Contoso: managed 24x7 cloud support for 40 customers on Azure, and supported the ITIL audit.", False),  # a new name
    ("Led 24x7 cloud support for 40 customers on Azure, and supported the ITIL audit.", False),  # a larger role
    ("Supported 24x7 cloud support for 40 customers on Azure, and managed the ITIL audit.", False),  # roles swapped
    ("Managed 24x7 cloud support for 45 customers on Azure, and supported the ITIL audit.", False),  # another number
    ("Managed 24x7 cloud support for 40% customers on Azure, and supported the ITIL audit.", False),  # another unit
    ("Managed 24x7 cloud support for 40 customers on Azure, and supported the entire ITIL audit.", False),  # scope
    ("Managed 24x7 cloud support for 40 customers on Azure, and supported the [confidential] audit.", False),
    ("Managed 24x7 cloud support for 40 customers on Azure.", False),  # something lost
    ("", False),
])
def test_a_reworded_line_says_exactly_what_its_draft_says(new, ok):
    from cp_docs.resume import faithful_rewrite

    assert faithful_rewrite(OLD, new) is ok


@pytest.mark.parametrize(("old", "new"), [
    ("Handled incidents for the storage team.", "Led incidents for the storage team."),
    ("Worked with solution architects on designs.", "Worked with solution architected on designed."),
    ("Did not lead the migration.", "Did lead the migration."),
    ("Helped reduce cost by up to 20%.", "Reduce cost by 20%."),
])
def test_a_negation_limit_or_noun_cannot_be_turned_into_a_claim(old, new):
    from cp_docs.resume import faithful_rewrite

    assert faithful_rewrite(old, old) and not faithful_rewrite(old, new)
