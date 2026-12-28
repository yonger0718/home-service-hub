"""Invented Firstrade files, and the two steps that import one."""

from decimal import Decimal
from io import BytesIO

HEADER = '"日期","交易類別","數量","說明","代號","賬戶類別","價格","金額"\n'
UNSUPPORTED = '"2026/3/3","其他","0","INVENTED CATEGORY","","現金","0.00","-3.00"'


def buy(day="2026/3/2", symbol="ZZZT", quantity="4", price="11.00"):
    return f'"{day}","買進","{quantity}","Zeta Test Corp","{symbol}","現金","{price}","-1.00"'


def sell(day="2026/3/4", symbol="ZZZT", quantity="4", price="12.00"):
    amount = Decimal(quantity) * Decimal(price)
    return f'"{day}","賣出","-{quantity}","Zeta Test Corp","{symbol}","現金","{price}","{amount:.2f}"'


def deposit(day="2026/3/3", amount="70.00", note="INVENTED DEPOSIT"):
    return f'"{day}","存款","0","{note}","","現金","0.00","{amount}"'


def dividend_note(tax="3.00000", name="Zeta Test Corp"):
    note = f"{name} CASH DIV ON 5 SHS REC 02/27/26 PAY 03/03/26 NON-QUALIFIED DIVIDEND"
    return note if tax is None else f"{note} NON-RES TAX WITHHELD ${tax}"


def dividend(day="2026/3/3", amount="10.00", tax="3.00000", symbol="ZZZT", note=None):
    """A dividend before tax; the withheld tax is in the description only, as in the broker's export."""
    return f'"{day}","股息","0","{dividend_note(tax) if note is None else note}","{symbol}","現金","0.00","{amount}"'


def lending_note(tax="0.06000", month="Feb2026"):
    """A fully-paid-lending rebate's description: with withheld tax, the due date and a rate stand before the amount."""
    note = f"FULLYPAID LENDING REBATE {month} REBATE"
    return f"{note} DUE 12/31/2040 0.000" if tax is None else f"{note} NON-RES TAX WITHHELD DUE 12/31/2040 0.000 ${tax}"


def lending_rebate(day="2026/3/3", amount="0.20", tax="0.06000", note=None, action="利息收入", symbol=""):
    """A lending rebate before tax, in the interest category; the withheld tax is in the description only. The
    broker's export has no 代號 on such a line."""
    return f'"{day}","{action}","0","{lending_note(tax) if note is None else note}","{symbol}","現金","0.00","{amount}"'


def csv(*lines) -> bytes:
    return (HEADER + "\n".join(lines) + "\n").encode()


def post(client, raw, *, dry_run, confirmation=None, route="csv", filename="x.csv"):
    return client.post(
        f"/api/portfolio/imports/{route}", params={"dry_run": str(dry_run).lower()},
        files={"file": (filename, BytesIO(raw), "text/csv")},
        data={} if confirmation is None else {"confirmation": confirmation},
    )


def import_file(client, raw, **kwargs):
    """The import with the value of a dry run made just before, when the file's answer has one."""
    dry = post(client, raw, dry_run=True, **kwargs)
    check = dry.json().get("import_check") if dry.status_code == 200 else None
    return post(client, raw, dry_run=False, confirmation=check and check["confirmation"], **kwargs)
