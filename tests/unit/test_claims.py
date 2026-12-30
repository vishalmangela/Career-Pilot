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
    ("Managing 24x7 Azure cloud support for 40 customers, while also supporting the ITIL audit.", True),
    ("Contoso: managed 24x7 cloud support for 40 customers on Azure and supported the ITIL audit.", False),  # name at the start
    ("Managed 24x7 cloud support for 40 customers on Azure. Contoso supported the ITIL audit.", False),  # after a full stop
    ("Chaired 24x7 cloud support for 40 customers on Azure, and supported the ITIL audit.", False),  # an unusual verb
    ("Managed 24x7 cloud support for 40 customers on Azure, and supported the entire global ITIL audit.", False),  # scope
    ("Managed 24x7 Azure cloud support for 40 customers, and led the ITIL audit.", False),  # a larger role
    ("Managed 24x7 Azure cloud support for 45 customers, and supported the ITIL audit.", False),  # another number
    ("Managed 24x7 Azure cloud support, and supported the ITIL audit.", False),  # a number lost
    ("Managed 24x7 cloud support for 40 customers on Azure, and supported the Contoso audit.", False),  # a new name
    ("Managed 24x7 cloud support for 40 customers on Azure, and supported the [confidential] audit.", False),
    ("Managed 24x7 support, 40 customers.", False),
    ("", False),
])
def test_a_reworded_line_may_say_no_more_than_its_draft(new, ok):
    from cp_docs.resume import faithful_rewrite

    assert faithful_rewrite(OLD, new) is ok


def test_a_verb_hidden_inside_another_word_is_still_a_new_claim():
    from cp_docs.resume import faithful_rewrite

    assert not faithful_rewrite("Handled incidents for the storage team.", "Led incidents for the storage team.")
