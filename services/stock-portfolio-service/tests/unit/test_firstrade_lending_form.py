"""The one form a Firstrade lending rebate states its withheld tax in, slot by slot. Invented lines only.

A lending line is booked with a tax row only when its whole description is that form. Every other lending line gets
what the importer gave it before lending rebates were read (``tax_refund`` when it speaks of tax, its category
otherwise), or is flagged ``tax_unreadable``.
"""

import calendar
import csv as csv_module
import io
import random
import re
from decimal import ROUND_HALF_UP, Decimal

import pytest

from app.services import broker_firstrade_service
from tests.firstrade_files import csv

REBATE = Decimal("0.20")
FORM = "FULLYPAID LENDING REBATE Feb2026 REBATE NON-RES TAX WITHHELD DUE 12/31/2040 0.000 $0.06000"
NO_TAX = "FULLYPAID LENDING REBATE Feb2026 REBATE DUE 12/31/2040 0.000"
BOOKED = ([("interest", REBATE), ("fee", Decimal("-0.0600"))], [])
INTEREST_ONLY = ([("interest", REBATE)], [])
UNREADABLE = ([], ["tax_unreadable"])
REFUSED = ([], ["tax_refund"])  # what the importer answered for a lending line that speaks of tax, before this rule


def _line(note: str, amount: str = "0.20") -> str:
    """An interest line of the file; the description may hold quotes, commas and line breaks."""
    buffer = io.StringIO()
    writer = csv_module.writer(buffer, quoting=csv_module.QUOTE_ALL, lineterminator="")
    writer.writerow(["2026/3/3", "利息收入", "0", note, "", "現金", "0.00", amount])
    return buffer.getvalue()


def _outcome(note: str, amount: str = "0.20"):
    parsed = broker_firstrade_service.parse(csv(_line(note, amount)))
    return (
        [(row.payload["cash_flow_type"], row.payload["amount"]) for row in parsed.rows],
        [error.code for error in parsed.errors],
    )


def _form(**slots) -> str:
    """The form with one or more of its slots written otherwise."""
    parts = {"month": "Feb2026", "due": "12/31/2040", "rate": "0.000", "amount": "$0.06000", **slots}
    return "FULLYPAID LENDING REBATE {month} REBATE NON-RES TAX WITHHELD DUE {due} {rate} {amount}".format(**parts)


def test_the_form_is_booked_as_interest_and_its_tax() -> None:
    assert _outcome(FORM) == BOOKED
    assert _outcome(_form()) == BOOKED


# --- the four lines of the re-check -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("note", "answer"),
    [
        (_form(month="---"), UNREADABLE),
        (_form(month="0.15"), UNREADABLE),
        (_form(month="Feb_REFUND"), REFUSED),
        (FORM.replace("REBATE NON-RES", "REBATE\nNON-RES"), UNREADABLE),
    ],
    ids=["dashes for the month", "a number for the month", "a refund glued to the month", "a line break between parts"],
)
def test_the_lines_of_the_recheck_book_nothing(note, answer) -> None:
    assert _outcome(note) == answer


# --- the month --------------------------------------------------------------------------------------------------

_MONTHS = (
    "January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November",
    "December",
)
_MONTH_WORDS = sorted({word for name in _MONTHS for word in (name, name[:3])} | {"Sept"})


@pytest.mark.parametrize("word", _MONTH_WORDS)
def test_a_month_name_or_its_usual_short_form_with_a_year_is_the_month(word) -> None:
    for spelling in (word, word.upper(), word.lower()):
        assert _outcome(_form(month=f"{spelling}2026")) == BOOKED


@pytest.mark.parametrize(
    "month",
    [
        "Void2026", "Fee2026", "Prior2026", "TAX2026", "IRS2026", "NRA2026", "Febr2026", "Fe2026", "Feb26", "Feb20266",
        "Feb-2026", "Feb/2026", "2026Feb", "Feb2026.", "Feb", "2026", "Fév2026", "Feb２０２６", "Feb٢٠٢٦", "Ｆeb2026",
        "Septembers2026", "Sepember2026", "JuneJuly2026", "Feb2026Mar2027", "Q12026", "$5", "Feb_2026", "Feb,2026",
    ],
)
def test_anything_else_in_the_month_slot_is_flagged(month) -> None:
    assert _outcome(_form(month=month)) == UNREADABLE


@pytest.mark.parametrize(
    "month",
    ["Feb_REFUND", "REFUND2026", "ADJ2026", "RETURN2026", "REBATE2026", "CORRECT2026", "RECLAIM2026", "xREVERSx2026",
     "Feb2026REIMBURSED", "refund2026"],
)
def test_a_word_of_something_given_back_in_the_month_slot_keeps_the_earlier_refusal(month) -> None:
    assert _outcome(_form(month=month)) == REFUSED


# --- given-back wording, however it is glued ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "word",
    ["REFUND", "REFUNDED", "XREFUNDX", "CORRECTION2026", "Feb_REFUND", "2026ADJ", "PRE-RETURN", "_REIMBURSED_",
     "unReversed", "RECLAIM$", "REBATE", "xRebatex", "9CORRECT9"],
)
def test_given_back_wording_glued_to_anything_keeps_the_earlier_refusal(word) -> None:
    tokens = FORM.split(" ")
    for position in range(3, len(tokens) + 1):  # after the name, between any two parts, and after the amount
        assert _outcome(" ".join(tokens[:position] + [word] + tokens[position:])) == REFUSED, position
    for index in range(3, len(tokens)):  # glued to a part, before it and after it
        if index == 4:
            continue  # the second REBATE is the form's own; see the next test
        for glued in (f"{word}_{tokens[index]}", f"{tokens[index]}_{word}", f"{tokens[index]}{word}"):
            assert _outcome(" ".join(tokens[:index] + [glued] + tokens[index + 1:])) == REFUSED, glued


@pytest.mark.parametrize("second", ["REBATES", "REBATE_X", "XREBATE", "REBATE-CORRECTION", "REBATED", "REBATE2026"])
def test_only_the_whole_word_is_the_forms_own_second_rebate(second) -> None:
    assert _outcome(FORM.replace("Feb2026 REBATE ", f"Feb2026 {second} ")) == REFUSED


def test_given_back_wording_without_a_word_of_tax_is_booked_by_its_category_as_before() -> None:
    assert _outcome("FULLYPAID LENDING REBATE Feb_REFUND REBATE DUE 12/31/2040 0.000") == INTEREST_ONLY
    assert _outcome("FULLYPAID LENDING REBATE Feb2026 REBATE XADJX $0.06") == INTEREST_ONLY


# --- what stands between the parts --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "blank", [" ", "  ", "\t", "\t\t", " \t ", "     "], ids=["one", "two", "tab", "two tabs", "mixed", "five"]
)
def test_spaces_and_tabs_between_the_parts_state_nothing(blank) -> None:
    note = FORM.replace(" ", blank)

    parsed = broker_firstrade_service.parse(csv(_line(note)))

    assert parsed.errors == []
    paid, tax = parsed.rows
    assert (paid.payload["note"], tax.payload["note"]) == (note, "TAX WITHHELD ON: " + note)  # as the file has it
    assert (paid.payload["amount"], tax.payload["amount"]) == (REBATE, Decimal("-0.0600"))


@pytest.mark.parametrize(
    "other",
    ["\n", "\r\n", "\r", "\xa0", "\u2003", "\u3000", "\x0b", "\x0c", "\x1f", "\u200b", "\u00ad", " \n ", "_", "-", ",", ""],
    ids=[
        "line break", "carriage return and line break", "carriage return", "no-break space", "em space",
        "ideographic space", "vertical tab", "form feed", "unit separator", "zero-width space", "soft hyphen",
        "line break among blanks", "underscore", "hyphen", "comma", "nothing",
    ],
)
def test_anything_but_spaces_and_tabs_between_two_parts_is_flagged(other) -> None:
    tokens = FORM.split(" ")
    glue = other in ("_", "-", ",", "", "\u200b", "\u00ad")  # no blank of any kind
    for index in range(1, len(tokens)):
        note = " ".join(tokens[:index]) + other + " ".join(tokens[index:])
        answer = _outcome(note)
        assert answer[0] == [], note  # never booked
        # Glued inside the name, the line is no lending line; glued to the name's or the form's own REBATE, that
        # word is no longer one by itself. Both are refused as before lending rebates were read.
        assert answer == (REFUSED if glue and index <= 5 else UNREADABLE), note


@pytest.mark.parametrize("around", [" ", "\t", "\n", "\xa0", "\r\n", "\u3000", " \t\n "])
def test_blanks_of_any_kind_around_the_description_are_trimmed_as_for_every_row(around) -> None:
    for note in (FORM + around, around + FORM, around + FORM + around):
        parsed = broker_firstrade_service.parse(csv(_line(note)))

        assert parsed.errors == []
        assert [row.payload["note"] for row in parsed.rows] == [FORM, "TAX WITHHELD ON: " + FORM]


# --- the words ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("note", "answer"),
    [
        (FORM.replace("FULLYPAID", "FULLY PAID"), REFUSED),
        (FORM.replace("FULLYPAID", "FULLYPAlD"), REFUSED),
        (FORM.replace("FULLYPAID LENDING", "FULLYPAID-LENDING"), REFUSED),
        (FORM.replace("LENDING REBATE Feb", "LENDING REBATES Feb"), REFUSED),
        (FORM.replace("FULLYPAID", "THE FULLYPAID"), REFUSED),
        (FORM.replace("Feb2026 REBATE", "Feb2026 REBAT"), UNREADABLE),
        (FORM.replace("Feb2026 REBATE ", "Feb2026 "), UNREADABLE),
        (FORM.replace("NON-RES", "NON RES"), UNREADABLE),
        (FORM.replace("NON-RES", "NONRES"), UNREADABLE),
        (FORM.replace("NON-RES", "NON-RES."), UNREADABLE),
        (FORM.replace("NON-RES", "NON-RESIDENT"), UNREADABLE),
        (FORM.replace("NON-RES", "NON-RE\u017f"), UNREADABLE),
        (FORM.replace("TAX", "TAXES"), UNREADABLE),
        (FORM.replace("WITHHELD", "WITHHOLD"), UNREADABLE),
        (FORM.replace("WITHHELD", "W\u0130THHELD"), UNREADABLE),
        (FORM.replace("WITHHELD", "W\u0131THHELD"), UNREADABLE),
        (FORM.replace("DUE", "DUE:"), UNREADABLE),
        (FORM.replace("DUE", "DU"), UNREADABLE),
        (FORM.replace("DUE ", ""), UNREADABLE),
        (FORM.replace("TAX WITHHELD", "WITHHELD TAX"), UNREADABLE),
        (FORM + " " + FORM, REFUSED),
        (FORM.replace("NON-RES TAX WITHHELD DUE", "NON-RES TAX WITHHELD DUE DUE"), UNREADABLE),
    ],
    ids=[
        "the name in two words", "a letter of the name mistaken", "the name hyphened", "rebates in the name",
        "a word before the name", "the second rebate cut short", "no second rebate", "non res", "nonres",
        "a point after non-res", "non-resident", "a long s", "taxes", "withhold", "a dotted capital i", "a dotless i",
        "a colon after due", "due cut short", "no due", "two words in another order", "the form twice", "due twice",
    ],
)
def test_the_words_are_spelled_as_the_form_spells_them(note, answer) -> None:
    assert _outcome(note) == answer


@pytest.mark.parametrize("note", [FORM.upper(), FORM.lower(), FORM.title(), FORM.swapcase()])
def test_the_case_of_the_words_states_nothing(note) -> None:
    assert _outcome(note) == BOOKED


# --- the due date ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("due", ["12/31/2040", "02/29/2040", "01/01/2001", "06/30/1999"])
def test_a_day_of_the_calendar_is_the_due_date(due) -> None:
    assert _outcome(_form(due=due)) == BOOKED


@pytest.mark.parametrize(
    "due",
    ["13/45/2040", "02/30/2040", "02/29/2039", "00/10/2040", "12/00/2040", "12/32/2040", "12/31/0000", "2/5/2040",
     "12-31-2040", "12.31.2040", "12/31/40", "12/31/20400", "2040/12/31", "31/12/2040", "١٢/٣١/٢٠٤٠", "１２/31/2040",
     "12/31/2040.", "12/31", "12/31/2040/1", "1e/31/2040", "+1/31/2040", "1/31/2040/", "TODAY"],
)
def test_anything_else_in_the_date_slot_is_flagged(due) -> None:
    assert _outcome(_form(due=due)) == UNREADABLE


# --- the rate -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("rate", ["0.000", "0", "30.000", "0.5", "12", "007.250"])
def test_digits_with_at_most_one_point_among_them_are_the_rate(rate) -> None:
    assert _outcome(_form(rate=rate)) == BOOKED


@pytest.mark.parametrize(
    "rate",
    ["1e3", ".", "0.000.1", ".5", "5.", "0,000", "-0.5", "+0.5", "0.000%", "٠.٠٠٠", "０.000", "0x10", "1_000", "0..5",
     "$0.01000", "N/A", "0.000/", "1/2"],
)
def test_anything_else_in_the_rate_slot_is_flagged(rate) -> None:
    assert _outcome(_form(rate=rate)) == UNREADABLE


def test_a_form_without_a_rate_or_with_two_is_flagged() -> None:
    assert _outcome(FORM.replace(" 0.000 ", " ")) == UNREADABLE
    assert _outcome(FORM.replace(" 0.000 ", " 0.000 0.300 ")) == UNREADABLE


# --- the amount -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("amount", "tax"),
    [("$0.06000", "-0.0600"), ("$0.06", "-0.0600"), ("$ 0.06", "-0.0600"), ("$\t0.06", "-0.0600"), ("$  0.1", "-0.1000"),
     ("$00.06", "-0.0600"), ("$0.060004", "-0.0600"), ("$0.06005", "-0.0601")],
)
def test_one_plain_number_after_the_dollar_sign_is_the_tax(amount, tax) -> None:
    assert _outcome(_form(amount=amount)) == ([("interest", REBATE), ("fee", Decimal(tax))], [])


def test_an_amount_with_thousands_is_read_whole() -> None:
    assert _outcome(_form(amount="$1,000.00"), amount="2,500.00") == (
        [("interest", Decimal("2500.00")), ("fee", Decimal("-1000.0000"))], [],
    )
    assert _outcome(_form(amount="$1,000.00")) == UNREADABLE  # more than a rebate of 0.20


@pytest.mark.parametrize(
    "amount",
    ["$.06", "$0.06.", "$-0.06", "$+0.06", "$0.06USD", "$0.0６", "$٠.٠٦", "$0,06", "$1,00.00", "$,100.00", "$0.06e0",
     "$0_06", "$$0.06", "US$0.06", "＄0.06", "$", "0.06", "$0.06%", "$0.06,", "$ 0.06 0.01", "$0.06/2", "$(0.06)",
     "$0.06-", "$0 .06", "$1,000,00", "$0.06\u200b", "€0.06", "$0x06", "$1e-2"],
)
def test_anything_else_in_the_amount_slot_is_flagged(amount) -> None:
    assert _outcome(_form(amount=amount), amount="5,000.00") == UNREADABLE


# --- every description that books is the form ------------------------------------------------------------------------

_DIGITS = "0123456789"
_UPPER_MONTHS = {word.upper() for word in _MONTH_WORDS}
# The words by which the importer takes a description to speak of tax, as they were before lending rebates were read.
_SPEAKS_OF_TAX = re.compile(r"\bTAX(?:ES)?\b|WITHH[EO]LD|W/H|NON-RES|\bNRA\b|\bIRS\b|\b1042|FATCA", re.IGNORECASE)


def _all_digits(text: str) -> bool:
    return text != "" and all(character in _DIGITS for character in text)


def _stated_tax(description: str) -> str | None:
    """The amount after the dollar sign when the description is the form, else ``None``. Written by hand, token by
    token, and shares nothing with the importer but the trimming of the cell."""
    text = description.strip()
    if not text.isascii():
        return None
    tokens = [token for token in text.replace("\t", " ").split(" ") if token]
    if len(tokens) == 12 and tokens[11][:1] == "$":
        amount = tokens[11][1:]
    elif len(tokens) == 13 and tokens[11] == "$":
        amount = tokens[12]
    else:
        return None
    words = [token.upper() for token in tokens[:11]]
    if words[:3] != ["FULLYPAID", "LENDING", "REBATE"] or words[4:9] != ["REBATE", "NON-RES", "TAX", "WITHHELD", "DUE"]:
        return None
    month, due, rate = words[3], tokens[9], tokens[10]
    if not _all_digits(month[-4:]) or len(month[-4:]) != 4 or month[:-4] not in _UPPER_MONTHS:
        return None
    if len(due) != 10 or due[2] != "/" or due[5] != "/" or not _all_digits(due[:2] + due[3:5] + due[6:]):
        return None
    month_number, day, year = int(due[:2]), int(due[3:5]), int(due[6:])
    if year < 1 or not 1 <= month_number <= 12 or not 1 <= day <= calendar.monthrange(year, month_number)[1]:
        return None
    whole, point, fraction = rate.partition(".")
    if not _all_digits(whole) or (point and not _all_digits(fraction)):
        return None
    whole, point, fraction = amount.partition(".")
    if point and not _all_digits(fraction):
        return None
    groups = whole.split(",")
    if not all(_all_digits(group) for group in groups):
        return None
    if len(groups) > 1 and (len(groups[0]) > 3 or any(len(group) != 3 for group in groups[1:])):
        return None
    return amount


def _expected(description: str) -> tuple[str, tuple]:
    """(why, the only answers allowed) for a lending-like description on an interest line of 0.20."""
    stated = _stated_tax(description)
    if stated is None:
        earlier = REFUSED if _SPEAKS_OF_TAX.search(description.strip()) else INTEREST_ONLY
        return "not the form", (earlier, UNREADABLE)
    tax = Decimal(stated.replace(",", "")).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    if tax >= REBATE:
        return "the form, a tax that does not fit", (UNREADABLE,)
    if tax == 0:
        return "the form, a tax of nothing", (INTEREST_ONLY,)
    return "the form", (([("interest", REBATE), ("fee", -tax)], []),)


_CHARACTERS = list("AEFRXaefz0159 \t\n$.,/-_%#:\"'") + ["\xa0", "\u017f", "\u0660", "\uff10", "\u200b", "\u00e9"]
_SLOTS = {  # other spellings of a slot that leave the form the form
    3: ["Mar2027", "sept2031", "DECEMBER1999", "May2026"],
    9: ["02/29/2040", "01/01/2001", "06/30/2033"],
    10: ["0", "12", "30.000", "0.5"],
    11: ["$0.01000", "$0.19", "$ 0.05", "$0.00001", "$0", "$0.2", "$3.00", "$1,000.00"],
}
_TOKENS = [
    "REFUND", "CORRECTION", "ADJ", "REVERSAL", "REBATE", "TAX", "NON-RES", "WITHHELD", "DUE", "FULLYPAID", "LENDING",
    "$0.01000", "$0.00001", "$0.50", "$", "0.000", "0", "12/31/2040", "02/30/2040", "Feb2026", "Mar2027", "Void2026",
    "PAID", "%", "0.01000",
]


def _mutated(random_: random.Random, text: str) -> str:
    kind = random_.randrange(12)
    if kind >= 9:  # a slot written otherwise, or a blank made longer
        tokens = text.split(" ")
        at = random_.choice(sorted(_SLOTS))
        if kind == 11 or at >= len(tokens):
            return text.replace(" ", random_.choice(["  ", "\t", " \t"]), 1)
        return " ".join(tokens[:at] + [random_.choice(_SLOTS[at])] + tokens[at + 1:])
    if kind < 3 and text:
        at = random_.randrange(len(text) + 1)
        character = random_.choice(_CHARACTERS)
        if kind == 0:
            return text[:at] + character + text[at:]
        if kind == 1:
            return text[:at] + text[at + 1:]
        return text[:at] + character + text[at + 1:]
    tokens = text.split(" ")
    at = random_.randrange(len(tokens))
    if kind == 3:
        return " ".join(tokens[:at] + [random_.choice(_TOKENS)] + tokens[at:])
    if kind == 4:
        return " ".join(tokens[:at] + tokens[at + 1:])
    if kind == 5:
        return " ".join(tokens[:at] + [random_.choice(_TOKENS)] + tokens[at + 1:])
    if kind == 6:
        return " ".join(tokens[:at] + [tokens[at]] + tokens[at:])
    if kind == 7 and at + 1 < len(tokens):
        return " ".join(tokens[:at] + [tokens[at + 1], tokens[at]] + tokens[at + 2:])
    return " ".join(tokens[:at] + [tokens[at] + random_.choice(_TOKENS)] + tokens[at + 1:])


def test_a_changed_description_books_tax_only_when_it_is_still_the_form() -> None:
    random_ = random.Random(590602)
    seen: dict[str, int] = {}
    booked_tax = 0
    bases = (FORM, FORM, FORM, NO_TAX, _form(amount="$ 0.06"), _form(month="September2031", rate="12"))
    for _ in range(6000):
        description = random_.choice(bases)
        for _ in range(random_.choice((1, 1, 1, 2, 3))):
            description = _mutated(random_, description)
        why, allowed = _expected(description)
        answer = _outcome(description)
        assert answer in allowed, (why, description, answer)
        seen[why] = seen.get(why, 0) + 1
        if any(kind == "fee" for kind, _amount in answer[0]):
            booked_tax += 1
            assert _stated_tax(description) is not None, description
    # The changes reach every kind of answer: a run that only ever leaves the form proves nothing.
    assert seen["not the form"] > 3000 and seen["the form"] > 100 and booked_tax == seen["the form"]
    assert seen.get("the form, a tax that does not fit", 0) > 0 and seen.get("the form, a tax of nothing", 0) > 0


def test_the_matcher_of_this_file_agrees_with_the_importer_on_the_form_itself() -> None:
    assert _stated_tax(FORM) == "0.06000" and _stated_tax(NO_TAX) is None
    assert _stated_tax(_form(amount="$ 1,000.00")) == "1,000.00"
    for note in (_form(month="Void2026"), _form(due="02/30/2040"), _form(rate="1e3"), _form(amount="$.06"), FORM + " X"):
        assert _stated_tax(note) is None
