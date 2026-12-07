"""Receipt Scanning: photo in, draft out; a person checks the draft; saving writes the bill and its items.

Reading never saves. Saving checks every field again, and a possible copy raises a duplicate_bill flag without blocking;
a value read with doubt and saved unchanged raises an unclear_bill flag, for a person to check against the photo.
"""
from __future__ import annotations

from .images import images

import hashlib
import json
import re
from datetime import date

from .. import db
from . import categories, duplicates, reading
from .model import model_categorizer
from .names import shop_key

MAX_ITEMS = reading.MAX_ITEMS
MAX_CENTS = 10**9


class Refused(Exception):
    def __init__(self, reason: str, status: int = 400):
        self.reason, self.status = reason, status
        super().__init__(reason)


def person(conn, person_id: str) -> dict:
    found = conn.execute("select * from people where id = ?", (person_id,)).fetchone()
    if not found:
        raise Refused("person_not_found", 404)
    return found


def saved_items(conn) -> list[dict]:
    """Items of saved bills, for learning categories from what people picked before."""
    return conn.execute("""select i.id, i.description, i.category, b.bill_date from bill_items i
                           join bills b on b.id = i.bill_id where b.status = 'saved'""").fetchall()


def saved_bills(conn, person_id: str) -> list[dict]:
    return conn.execute("""select id, person_id, shop, bill_date, total_cents, status from bills
                           where person_id = ? and status = 'saved'""", (person_id,)).fetchall()


def read_photo(photo: bytes, reader=None) -> tuple[bytes, dict]:
    """The cleaned photo and the reader's answer. A photo read before is answered from the cache, so it is never read
    (or sent to the model) twice; a new photo needs the reader."""
    image = reading.normalized_image(photo)
    name = f"{hashlib.sha256(photo).hexdigest()}.json"
    for cache in (db.draft_cache(), db.read_cache()):  # the seed's answers, then bills read on this machine
        if (cache / name).exists():
            return image, json.loads((cache / name).read_text(encoding="utf-8"))
    reader = reader if reader is not None else reading.reader_from_env()
    if reader is None:
        raise Refused("reader_off", 503)
    result = reader.analyze(image)
    db.read_cache().mkdir(parents=True, exist_ok=True)  # git-ignored: a real bill's full text stays off GitHub
    (db.read_cache() / name).write_text(json.dumps(result), encoding="utf-8")
    return image, result


READER_DOWN = {"receipt_reader_unavailable", "reader_off"}
UPLOAD_KEY = re.compile(r"[0-9a-f]{64}")


def check_person(person_id: str) -> dict:
    with db.session() as conn:
        return person(conn, person_id)


def keep_upload(photo: bytes) -> str:
    """Keeps the photo as sent, under its hash, for the scan workflow's steps. Returns the key."""
    key = hashlib.sha256(photo).hexdigest()
    folder = db.photo_dir() / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    if not (folder / key).exists():
        (folder / key).write_bytes(photo)
    return key


def upload(key: str) -> bytes:
    if not isinstance(key, str) or not UPLOAD_KEY.fullmatch(key):
        raise Refused("upload_not_found", 404)
    try:
        return (db.photo_dir() / "uploads" / key).read_bytes()
    except FileNotFoundError:
        raise Refused("upload_not_found", 404) from None


def read_upload(key: str, reader=None) -> None:
    """Step 1 of a scan: the reader's answer for this photo, from the cache or the reader, saved by photo hash."""
    read_photo(upload(key), reader)


def scan_upload(key: str, person_id: str, draft_id: str, reader=None) -> dict:
    """Step 2 of a scan: the draft. Safe to run again: a draft already made under this id is returned as it is."""
    with db.session() as conn:
        made = conn.execute("select body from drafts where id = ?", (draft_id,)).fetchone()
    if made:
        return json.loads(made["body"])
    return scan(upload(key), person_id, reader, draft_id=draft_id)


NAMES = {"merchant": "shop", "date": "bill_date", "total_cents": "total_cents", "tax_cents": "tax_cents",
         "currency": "currency"}


def known_shop(read: str | None, bills: list[dict]) -> str | None:
    """The shop as this person's saved bills spell it, when the name read is the same shop ("WALMART #5521" is their
    "Walmart"), so one shop keeps one name; otherwise the name as printed."""
    key = shop_key(read)
    if not key:
        return read
    same = [bill for bill in bills if shop_key(bill["shop"]) == key]
    return max(same, key=lambda bill: bill["bill_date"] or "")["shop"] if same else read


def scan(photo: bytes, person_id: str, reader=None, draft_id: str | None = None) -> dict:
    with db.session() as conn:
        person(conn, person_id)
    image, result = read_photo(photo, reader)
    read = reading.draft_fields(result)
    fields = read["fields"]
    draft_id = draft_id or db.new_id("d")
    photo_key = draft_id
    images().put(photo_key, reading.private_image(image, result))
    with db.session() as conn:
        bills = saved_bills(conn, person_id)
        shop = known_shop(fields["merchant"], bills)
        items = categories.categorize(fields["items"], shop, saved_items(conn), model_categorizer())
        bill = {"person_id": person_id, "shop": shop, "bill_date": fields["date"], "total_cents": fields["total_cents"]}
        copies = duplicates.possible_copies(bill, bills) if all(bill.values()) else []
        needs_check = [NAMES[key] for key in read["needs_review"] if key in NAMES]
        needs_check += [key for key in ("shop", "bill_date", "total_cents") if bill[key] is None and key not in needs_check]
        needs_check += [f"items[{n}].category" for n, item in enumerate(items) if item["needs_check"]]
        draft = {"draft_id": draft_id, "person_id": person_id, "shop": shop, "bill_date": fields["date"],
                 "total_cents": fields["total_cents"], "tax_cents": fields["tax_cents"],
                 "items": [{key: item.get(key) for key in ("description", "quantity", "total_cents", "category",
                                                           "method", "needs_check")} for item in items],
                 "possible_duplicate_of": [copy["id"] for copy in copies], "needs_check": needs_check}
        conn.execute("insert into drafts (id, person_id, photo_key, body, created_at) values (?, ?, ?, ?, ?)",
                     (draft_id, person_id, photo_key, json.dumps(draft), db.now()))
    return draft


def _cents(value, name: str, allow_none: bool = False) -> int | None:
    if value is None and allow_none:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= MAX_CENTS:
        raise Refused(f"invalid_{name}", 422)
    return value


def checked(body: dict) -> dict:
    """The person's edited draft, every field checked again: nothing from the screen is trusted."""
    shop = body.get("shop")
    if not isinstance(shop, str) or not shop.strip() or len(shop) > 200:
        raise Refused("invalid_shop", 422)
    try:
        bill_date = date.fromisoformat(str(body.get("bill_date"))).isoformat()
    except ValueError:
        raise Refused("invalid_bill_date", 422) from None
    if bill_date > date.today().isoformat():
        raise Refused("bill_date_in_future", 422)
    total, tax = _cents(body.get("total_cents"), "total"), _cents(body.get("tax_cents"), "tax", allow_none=True)
    items = body.get("items")
    if not isinstance(items, list) or not items or len(items) > MAX_ITEMS:
        raise Refused("invalid_items", 422)
    clean = []
    for item in items:
        if not isinstance(item, dict) or item.get("category") not in categories.CATEGORIES:
            raise Refused("item_category_required", 422)
        description = item.get("description")
        if description is not None and (not isinstance(description, str) or len(description) > 120):
            raise Refused("invalid_item_description", 422)
        quantity = item.get("quantity")
        if quantity is not None and not re.fullmatch(r"\d{1,9}(\.\d{1,3})?", str(quantity)):
            raise Refused("invalid_item_quantity", 422)
        clean.append({"description": description, "quantity": None if quantity is None else str(quantity),
                      "total_cents": _cents(item.get("total_cents"), "item_total", allow_none=True),
                      "category": item["category"]})
    return {"shop": shop.strip(), "bill_date": bill_date, "total_cents": total, "tax_cents": tax, "items": clean}


def _follow_up(conn, bill_id: str, person_id: str) -> None:
    """The work that must follow this save (matching it to card lines, the graph), written in the same commit as the
    bill, so neither is ever there without the other. app/flows runs it and marks it done; flows.catch_up runs what
    failed again."""
    conn.execute("""insert into pending_work (id, kind, bill_id, person_id, tries, created_at)
                    values (?, 'bill_saved', ?, ?, 0, ?)""", (db.new_id("w"), bill_id, person_id, db.now()))


# A bill the reader read with doubt (a blurry, torn or faded receipt: confidence under 0.85, reading.py) and saved with
# that doubtful value unchanged is an unclear receipt: a person checks it against the photo before it counts as clean.
# A value the person corrected was looked at already, so it raises nothing.
UNCLEAR = {"shop": "merchant name", "bill_date": "date", "total_cents": "total", "tax_cents": "tax"}


def _listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _unclear(draft: dict, values: dict) -> str | None:
    """The unclear_bill flag's words, or None when every doubtful value was corrected (or nothing was doubtful)."""
    needs = draft.get("needs_check") or []
    doubtful = [key for key in UNCLEAR if key in needs and draft.get(key) is not None and values.get(key) == draft.get(key)]
    if doubtful:
        names = [UNCLEAR[key] for key in doubtful]
        verb = "was" if len(names) == 1 else "were"
        return (f"The {_listed(names)} {verb} hard to read on this receipt. Check {'it' if len(names) == 1 else 'them'} "
                "against the photo, then mark it as reviewed.")
    # A receipt so faded that part of it could not be read at all (no date, no items, a currency in doubt) is not to
    # be trusted where the reader was sure, either: one read "$116.00" for $12.16 and a garbled merchant, both with
    # full confidence. What was kept as read is checked against the photo.
    unread = [UNCLEAR[key] for key in ("shop", "bill_date", "total_cents") if draft.get(key) is None]
    unread += [] if draft.get("items") else ["items"]
    kept = [UNCLEAR[key] for key in ("shop", "total_cents")
            if draft.get(key) is not None and values.get(key) == draft.get(key)]
    if not kept or not (unread or "currency" in needs):
        return None
    what = f"Part of this receipt could not be read (the {_listed(unread)})" if unread else \
        "This receipt was hard to read"
    return (f"{what}. Check the {_listed(kept)} against the photo, then mark {'it' if len(kept) == 1 else 'them'} "
            "as reviewed.")


def save(draft_id: str, body: dict) -> dict:
    values = checked(body)
    with db.session() as conn:
        # Take the write lock before reading the draft: a second save of the same draft waits here, then sees it saved.
        conn.execute("begin immediate")
        draft = conn.execute("select * from drafts where id = ?", (draft_id,)).fetchone()
        if not draft:
            raise Refused("draft_not_found", 404)
        if draft["saved_bill_id"]:
            raise Refused("draft_already_saved", 409)
        owner = person(conn, draft["person_id"])
        bill_id = db.new_id("b")
        bill = {"id": bill_id, "person_id": owner["id"], **values}
        copies = duplicates.possible_copies(bill, saved_bills(conn, owner["id"]))
        conn.execute("""insert into bills (id, person_id, caretaker_id, shop, bill_date, total_cents, tax_cents,
                        photo_path, status, duplicate_of, created_at) values (?, ?, ?, ?, ?, ?, ?, ?, 'saved', ?, ?)""",
                     (bill_id, owner["id"], owner["caretaker_id"], values["shop"], values["bill_date"],
                      values["total_cents"], values["tax_cents"], draft["photo_key"],
                      copies[0]["id"] if copies else None, db.now()))
        for item in values["items"]:
            conn.execute("""insert into bill_items (id, bill_id, description, quantity, total_cents, category)
                            values (?, ?, ?, ?, ?, ?)""", (db.new_id("i"), bill_id, item["description"],
                                                          item["quantity"], item["total_cents"], item["category"]))
        flags = []
        if copies:
            first = copies[0]
            same = "same merchant, total and day" if first["why"] == "same_total_same_day" else "same merchant and total"
            day = date.fromisoformat(first["bill_date"])
            detail = (f"Possible duplicate of the {first['shop'] or 'same merchant'} receipt from {day:%b} {day.day}: {same}. "
                      "Review it before it is counted twice.")
            flag = {"id": db.new_id("f"), "kind": "duplicate_bill", "bill_id": bill_id, "detail": detail}
            conn.execute("""insert into flags (id, kind, bill_id, detail, status, created_at)
                            values (?, 'duplicate_bill', ?, ?, 'open', ?)""", (flag["id"], bill_id, detail, db.now()))
            flags.append(flag)
        unclear = _unclear(json.loads(draft["body"]), values)
        if unclear:
            flag = {"id": db.new_id("f"), "kind": "unclear_bill", "bill_id": bill_id, "detail": unclear}
            conn.execute("""insert into flags (id, kind, bill_id, detail, status, created_at)
                            values (?, 'unclear_bill', ?, ?, 'open', ?)""", (flag["id"], bill_id, unclear, db.now()))
            flags.append(flag)
        _follow_up(conn, bill_id, owner["id"])
        conn.execute("update drafts set saved_bill_id = ? where id = ?", (bill_id, draft_id))
    return {**bill, "status": "saved", "duplicate_of": copies[0]["id"] if copies else None, "flags": flags}


MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")


def draft_person(draft_id: str) -> str:
    with db.session() as conn:
        row = conn.execute("select person_id from drafts where id = ?", (draft_id,)).fetchone()
    if not row:
        raise Refused("draft_not_found", 404)
    return row["person_id"]


def bill_person(bill_id: str) -> str:
    with db.session() as conn:
        row = conn.execute("select person_id from bills where id = ?", (bill_id,)).fetchone()
    if not row:
        raise Refused("photo_not_found", 404)
    return row["person_id"]


def bills(person_id: str | None = None, month: str | None = None, category: str | None = None,
          people: frozenset[str] | None = None) -> list[dict]:
    """Saved bills, newest first. `people`: only these people's bills (None: everyone's)."""
    if month is not None and not MONTH.fullmatch(month):
        raise Refused("invalid_month", 422)
    if category is not None and category not in categories.CATEGORIES:
        raise Refused("invalid_category", 422)
    where, args = ["b.status = 'saved'"], []
    if person_id:
        where.append("b.person_id = ?")
        args.append(person_id)
    if people is not None:
        where.append(f"b.person_id in ({', '.join('?' * len(people)) or 'null'})")
        args.extend(sorted(people))
    if month:
        where.append("substr(b.bill_date, 1, 7) = ?")
        args.append(month)
    if category:
        where.append("exists (select 1 from bill_items c where c.bill_id = b.id and c.category = ?)")
        args.append(category)
    with db.session() as conn:
        rows = conn.execute(f"""select b.id, b.person_id, b.shop, b.bill_date, b.total_cents, b.tax_cents,
                                b.duplicate_of from bills b where {' and '.join(where)}
                                order by b.bill_date desc, b.created_at desc, b.id""", args).fetchall()
        ids = [row["id"] for row in rows]
        items: dict[str, list] = {i: [] for i in ids}
        flags: dict[str, list] = {i: [] for i in ids}
        for start in range(0, len(ids), 500):  # SQLite takes at most 999 values in one query
            part = ids[start:start + 500]
            marks = ", ".join("?" * len(part))
            for item in conn.execute(f"""select bill_id, description, quantity, total_cents, category from bill_items
                                          where bill_id in ({marks}) order by rowid""", part).fetchall():
                items[item.pop("bill_id")].append(item)
            for flag in conn.execute(f"""select bill_id, id, kind, detail from flags
                                          where status = 'open' and bill_id in ({marks}) order by created_at, id""",
                                     part).fetchall():
                flags[flag.pop("bill_id")].append(flag)
        for row in rows:
            row["items"], row["open_flags"] = items[row["id"]], flags[row["id"]]
    return rows


def photo(bill_id: str) -> bytes:
    """The receipt's original photo. A demo receipt saved without one gets the seed's photo of it, stored the first
    time it is asked for (seed_loader.demo_photo); any other receipt without a photo has none."""
    with db.session() as conn:
        row = conn.execute("select photo_path from bills where id = ?", (bill_id,)).fetchone()
    if row and not row["photo_path"]:
        from .. import seed_loader
        image = seed_loader.demo_photo(bill_id)
        if image is not None:
            key = f"seed_{bill_id}"
            images().put(key, image)
            with db.session() as conn:
                conn.execute("update bills set photo_path = ? where id = ? and photo_path is null", (key, bill_id))
            return image
    if not row or not row["photo_path"]:
        raise Refused("photo_not_found", 404)
    try:
        return images().get(row["photo_path"])
    except FileNotFoundError:
        raise Refused("photo_not_found", 404) from None
