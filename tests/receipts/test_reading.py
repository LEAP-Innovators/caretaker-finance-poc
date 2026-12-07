"""The reading core, without a database: the printed lines, the fields picked from them (by the words, and by the
model with its picks checked against the paper), the draft, and the photo kept private."""
from __future__ import annotations

import io
import sys

import pytest
from PIL import Image

from app import llm
from app.receipts import reading as receipts
from app.receipts.printed import photo


def image_bytes():
    result = io.BytesIO()
    Image.new("RGB", (200, 300), "white").save(result, "PNG")
    return result.getvalue()


def answer(*texts, confidence=0.98, picked=None, width=200, height=400):
    """A reader's answer: one line per text, 20 px tall, 30 px apart, the whole width."""
    return {"reader": receipts.READER, "width": width, "height": height, "picked": picked,
            "lines": [{"text": text, "box": [20, 20 + 30 * n, 180, 40 + 30 * n],
                       "confidence": confidence[n] if isinstance(confidence, list) else confidence}
                      for n, text in enumerate(texts)]}


HILL = ("HILL PHARMACY", "10/20/2026  14:05", "Ibuprofen 200mg  2 x 4.00  8.00", "Bandages  4.00", "SUBTOTAL  12.00",
        "TAX  0.50", "TOTAL  12.50", "VISA  ****1234")


# --- the printed lines --------------------------------------------------------------------------------------------

def box(left, top, right, bottom):
    return [[left, top], [right, top], [right, bottom], [left, bottom]]


def test_boxes_side_by_side_are_one_line_left_to_right():
    lines = receipts.rows([box(300, 102, 380, 128), box(20, 100, 200, 126), box(20, 140, 120, 166)],
                          ["4.18", "Wheat  bread", "TOTAL"], [0.99, 0.91, 0.97])
    assert lines == [{"text": "Wheat bread  4.18", "box": [20, 100, 380, 128], "confidence": 0.91},
                     {"text": "TOTAL", "box": [20, 140, 120, 166], "confidence": 0.97}]


def test_a_tilted_photo_does_not_run_rows_together():
    """Each box half its height lower than the one before (a tilted photo): the rows stay whole and apart, not swallowed
    into one ever taller line (seen on real photos, 7 Dec), nor cut in two."""
    boxes, texts = [], []
    for row in range(4):
        for col in range(3):
            top = 100 + 30 * row + 12 * col
            boxes.append(box(20 + 120 * col, top, 120 + 120 * col, top + 24))
            texts.append(f"r{row}c{col}")
    lines = receipts.rows(boxes, texts, [0.9] * len(texts))
    assert [line["text"] for line in lines] == [f"r{row}c0  r{row}c1  r{row}c2" for row in range(4)]


def test_unusable_boxes_are_skipped():
    assert receipts.rows([box(0, 0, 10, 10), [[0, 0]], "x"], ["", "a", "b"], [0.9, "high", 0.9]) == []


# --- amounts, dates, quantities -----------------------------------------------------------------------------------

@pytest.mark.parametrize("text, cents", [
    ("TOTAL  45.66", [4566]), ("TOTAL $1,250.50", [125050]), ("TAX2.26", [226]), ("13.4926.98", [1349, 2698]),
    ("Refund -1.00", [None]), ("12.345", []), ("1,25", []), ("Store 214", []), ("2 x 19.00  38.00", [1900, 3800]),
])
def test_amounts_are_read_as_printed(text, cents):
    assert [c for _, c in receipts.amounts(text)] == cents


def test_one_amount_or_nothing():
    assert receipts.cents_of("$1,250.50") == 125050
    assert receipts.cents_of("12.50 and 3.00") is None and receipts.cents_of("12.5") is None
    assert receipts.cents_of("-1.00") is None and receipts.cents_of(None) is None


@pytest.mark.parametrize("text, day", [
    ("10/03/2026  09:14", "2026-10-03"), ("10/03/202609:14", "2026-10-03"), ("2026-10-03", "2026-10-03"),
    ("Nov 02, 2026 11:20 AM", "2026-11-02"), ("Nov 02, 202611:20 AM", "2026-11-02"), ("2026-11-0211:20", "2026-11-02"),
    ("Nov 02, 20261", None), ("10/03/26", "2026-10-03"), ("02/30/2026", None),
    ("Store 214", None), ("13/45/2026", None),
])
def test_a_real_date_or_none(text, day):
    assert receipts.day_of(text) == day


@pytest.mark.parametrize("text, quantity", [
    ("Milk  2 x 19.00  38.00", "2"), ("Oats  2.5 lb @ 3.50  8.75", "2.5"), ("Copay  0 x 25.00  0.00", None),
    ("Wheat bread  4.18", None), ("Vitamin D 1000  54.27", None), ("Screws 1 lb  2 @ 8.99  17.98", "2"),
])
def test_a_quantity_only_when_printed(text, quantity):
    assert receipts.quantity_of(text)[0] == quantity


# --- the fields by the words --------------------------------------------------------------------------------------

def test_the_words_pick_the_fields_and_the_items_between_header_and_summary():
    draft = receipts.draft_fields(answer(*HILL), [])
    assert draft["by"] == "words"
    fields = draft["fields"]
    assert (fields["merchant"], fields["date"], fields["total_cents"], fields["tax_cents"]) == (
        "HILL PHARMACY", "2026-10-20", 1250, 50)
    assert fields["items"] == [{"description": "Ibuprofen 200mg", "total_cents": 800, "quantity": "2"},
                               {"description": "Bandages", "total_cents": 400, "quantity": None}]
    assert (fields["payment_method"], fields["card_last_four"]) == ("card", "1234")


def test_subtotals_savings_and_item_counts_are_not_the_total():
    fields = receipts.draft_fields(answer("SHOP", "Soap  3.00", "SUBTOTAL  20.00", "TOTAL SAVINGS  5.00",
                                          "TOTAL ITEMS  2.00", "TOTAL  15.00"))["fields"]
    assert fields["total_cents"] == 1500


def test_tax_is_the_total_tax_line_or_the_only_tax_line():
    assert receipts.draft_fields(answer("SHOP", "STATE TAX  1.00", "CITY TAX  0.50", "TOTAL TAX  1.50",
                                        "TOTAL  11.50"))["fields"]["tax_cents"] == 150
    assert receipts.draft_fields(answer("SHOP", "STATE TAX  1.00", "CITY TAX  0.50",
                                        "TOTAL  11.50"))["fields"]["tax_cents"] is None  # two, none the sum: not guessed


def test_the_shop_is_a_name_near_the_top_not_a_greeting_address_or_number():
    fields = receipts.draft_fields(answer("Welcome!", "214 Main St", "Tel 555-0142", "CORNER MARKET", "TOTAL 1.00"))
    assert fields["fields"]["merchant"] == "CORNER MARKET"
    assert receipts.draft_fields(answer("TOTAL  1.00"))["fields"]["merchant"] is None


def test_a_card_word_among_the_items_is_not_a_payment():
    fields = receipts.draft_fields(answer("SHOP", "Greeting card  3.00", "TOTAL  3.00", "CASH  5.00"))["fields"]
    assert fields["payment_method"] == "cash"


# --- the fields by the model --------------------------------------------------------------------------------------

def picks(**changes):
    base = {"receipts": 1, "merchant": {"line": 0, "text": "Hill Pharmacy"},
            "date": {"line": 1, "text": "10/20/2026"}, "total": {"line": 6, "amount": "12.50"},
            "tax": {"line": 5, "amount": "0.50"},
            "items": [{"line": 2, "description": "Ibuprofen 200mg", "quantity": "2", "amount": "8.00"},
                      {"line": 3, "description": "Bandages", "quantity": None, "amount": "4.00"}]}
    return {**base, **changes}


def test_the_models_picks_are_kept_in_their_printed_form():
    draft = receipts.draft_fields(answer(*HILL, picked=picks()))
    assert draft["by"] == "model" and draft["fields"]["merchant"] == "HILL PHARMACY"
    assert draft["fields"]["items"][0] == {"description": "Ibuprofen 200mg", "total_cents": 800, "quantity": "2"}


@pytest.mark.parametrize("wrong", [
    {"total": {"line": 6, "amount": "12.05"}},  # not printed
    {"total": {"line": 4, "amount": "12.50"}},  # not on the line it names
    {"total": {"line": 99, "amount": "12.50"}},  # no such line
    {"total": {"line": True, "amount": "12.50"}},  # not a line number
    {"total": {"line": 6, "amount": 12.5}},  # not text as printed
    {"total": "12.50"},
])
def test_a_pick_that_does_not_hold_up_is_dropped_and_the_words_fill_in(wrong):
    assert "total_cents" not in receipts.checked(answer(*HILL)["lines"], picks(**wrong))
    draft = receipts.draft_fields(answer(*HILL, picked=picks(**wrong)))
    assert draft["fields"]["total_cents"] == 1250 and draft["by"] == "model"  # the total is the words', the rest the model's


def test_an_item_needs_its_name_and_its_own_amount_on_one_line():
    lines = answer(*HILL)["lines"]
    items = receipts.checked(lines, picks(items=[
        {"line": 2, "description": "Ibuprofen 200mg", "quantity": "2", "amount": "4.00"},  # the unit price
        {"line": 3, "description": "Bandages", "amount": "8.00"},  # another line's amount
        {"line": 3, "description": "Gauze", "amount": "4.00"},  # not printed
        {"line": 3, "description": "Bandages", "quantity": "7", "amount": "4.00"},  # a quantity not printed
    ]))["items"]
    assert items == [{"description": "Bandages", "total_cents": 400, "quantity": None, "line": 3}]


def test_a_count_run_into_the_name_is_the_count():
    """Seen on a tilted phone photo (7 Dec): the reader ran "Cough drops  2 x 3.49  6.98" together, and the model gave
    the name with "2x" in it and "2x" as the count."""
    lines = answer("LAKESIDE PHARMACY", "Cough drops2x 3.496.98", "Hand cream  7.25", "TOTAL  14.23")["lines"]
    items = receipts.checked(lines, {"items": [
        {"line": 1, "description": "Cough drops2x", "quantity": "2x", "amount": "6.98"},
        {"line": 2, "description": "Hand cream", "quantity": None, "amount": "7.25"}]})["items"]
    assert [(i["description"], i["quantity"], i["total_cents"]) for i in items] == [
        ("Cough drops", "2", 698), ("Hand cream", None, 725)]
    # No count from the model: the words' count on that line is used.
    [item] = receipts.checked(lines, {"items": [{"line": 1, "description": "Cough drops", "amount": "6.98"}]})["items"]
    assert item["quantity"] == "2"


def test_the_models_count_of_receipts_refuses_two_in_one_photo():
    with pytest.raises(receipts.ScanFailure, match="receipt_one_at_a_time"):
        receipts.draft_fields(answer(*HILL, picked=picks(receipts=2)))


def test_the_model_sees_no_full_card_number_and_a_bad_reply_is_no_picks(monkeypatch):
    sent = []
    replies = iter(['Here: {"receipts": 1, "total": {"line": 1, "amount": "9.00"}} done', "not json", "[1]"])

    def chat(messages, **kwargs):
        sent.append(messages[-1]["content"])
        return {"content": next(replies)}

    monkeypatch.setattr(llm, "on", lambda: True)
    monkeypatch.setattr(llm, "chat", chat)
    lines = answer("SHOP", "TOTAL  9.00", "Ref 4111 1111 1111 1111")["lines"]
    assert receipts.picked_by_model(lines) == {"receipts": 1, "total": {"line": 1, "amount": "9.00"}}
    assert "4111" not in sent[0] and "2: Ref [redacted]" in sent[0]
    assert receipts.picked_by_model(lines) is None and receipts.picked_by_model(lines) is None


def test_no_model_or_a_model_that_fails_gives_no_picks(monkeypatch):
    monkeypatch.setattr(llm, "on", lambda: False)
    assert receipts.picked_by_model(answer(*HILL)["lines"]) is None
    monkeypatch.setattr(llm, "on", lambda: True)

    def down(*args, **kwargs):
        raise llm.ModelOff()

    monkeypatch.setattr(llm, "chat", down)
    assert receipts.picked_by_model(answer(*HILL)["lines"]) is None


# --- the draft ----------------------------------------------------------------------------------------------------

def test_doubtful_values_and_pattern_values_are_flagged():
    draft = receipts.draft_fields(answer(*HILL, confidence=[0.97, 0.97, 0.97, 0.97, 0.97, 0.61, 0.97, 0.97]), [])
    assert draft["fields"]["tax_cents"] == 50
    assert {"tax_cents", "card_last_four", "payment_method"} <= set(draft["needs_review"])
    assert "card_last_four" not in draft["confidence"]


def test_missing_ambiguous_and_foreign_fields_are_not_invented():
    draft = receipts.draft_fields(answer("SHOP", "Item  5.00", "TOTAL CAD  5.00", "VISA ****1234 ending 5678"), [])
    assert draft["fields"]["date"] is None
    assert draft["fields"]["card_last_four"] is None  # two last fours: neither is guessed
    assert draft["fields"]["currency"] == "CAD" and "currency" in draft["needs_review"]
    assert "date" not in draft["needs_review"]  # empty is plain to see, not doubtful


def test_nothing_read_is_unreadable():
    for empty in ({"lines": []}, {}, {"lines": "x"}):
        with pytest.raises(receipts.ScanFailure, match="receipt_unreadable"):
            receipts.draft_fields(empty)


def test_vendor_matching_is_the_callers():
    """Without a shop list the draft has no vendor_id and does not flag one; with the caller's own list, an exact
    match is suggested."""
    draft = receipts.draft_fields(answer(*HILL))
    assert "vendor_id" not in draft["fields"] and "vendor_id" not in draft["needs_review"]
    listed = receipts.draft_fields(answer(*HILL), [{"id": "v1", "name": "Hill pharmacy"}])
    assert listed["fields"]["vendor_id"] == "v1"
    unknown = receipts.draft_fields(answer(*HILL), [{"id": "v2", "name": "Other"}])
    assert unknown["fields"]["vendor_id"] is None and "vendor_id" in unknown["needs_review"]


def test_each_read_value_says_where_it_sits_on_the_photo_as_parts_of_the_page():
    places = receipts.draft_fields(answer(*HILL))["places"]
    assert places == {"merchant": [0.1, 0.05, 0.8, 0.05], "date": [0.1, 0.125, 0.8, 0.05],
                      "total_cents": [0.1, 0.5, 0.8, 0.05], "tax_cents": [0.1, 0.425, 0.8, 0.05],
                      "items": [[0.1, 0.2, 0.8, 0.05], [0.1, 0.275, 0.8, 0.05]]}


def test_card_details_and_empty_values_get_no_box():
    places = receipts.draft_fields(answer("SHOP", "Item  5.00", "TOTAL  -5.00", "VISA ****1234"))["places"]
    assert set(places) == {"merchant", "items"}


@pytest.mark.parametrize("change", [
    lambda raw: raw.update(width=0),
    lambda raw: raw.pop("height"),
    lambda raw: raw["lines"][0].pop("box"),
    lambda raw: raw["lines"][0].update(box=[20, 20, 180]),
    lambda raw: raw["lines"][0].update(box=[20, 20, 260, 40]),  # wider than the photo
    lambda raw: raw["lines"][0].update(box=[20, 20, 20, 20]),
    lambda raw: raw["lines"][0].update(box=["a", 20, 180, 40]),
])
def test_a_box_that_does_not_fit_the_photo_is_left_out_rather_than_drawn_wrong(change):
    raw = answer(*HILL)
    change(raw)
    assert "merchant" not in receipts.draft_fields(raw, [])["places"]


def test_a_box_a_hair_past_the_edge_is_kept_inside_the_photo():
    raw = answer(*HILL)
    raw["lines"][0]["box"] = [-1, 0, 201, 20]
    assert receipts.draft_fields(raw, [])["places"]["merchant"] == [0.0, 0.0, 1.0, 0.05]


# --- the photo ----------------------------------------------------------------------------------------------------

def test_redacts_full_number_on_image_and_never_returns_it_as_a_field():
    raw = answer("SHOP", "TOTAL  5.00", "CARD 4111 1111 1111 1111", width=200, height=300)
    photo_kept = receipts.private_image(receipts.normalized_image(image_bytes()), raw)
    with Image.open(io.BytesIO(photo_kept)) as image:
        assert image.getpixel((100, 90))[0] < 10  # the card line (y 80 to 100) is black
        assert image.getpixel((100, 30))[0] > 200  # the shop line is not
    draft = receipts.draft_fields(raw, [])
    assert draft["fields"]["card_last_four"] is None and "4111" not in str(draft)
    raw["lines"][2].pop("box")
    with pytest.raises(receipts.ScanFailure, match="receipt_redaction_needed"):
        receipts.private_image(receipts.normalized_image(image_bytes()), raw)


def test_bad_images_and_size_are_refused_without_reading():
    with pytest.raises(receipts.ScanFailure, match="receipt_image_only"):
        receipts.normalized_image(b"not an image")
    with pytest.raises(receipts.ScanFailure, match="receipt_too_large"):
        receipts.normalized_image(b"x" * (receipts.MAX_IMAGE_BYTES + 1))


# --- the reader ---------------------------------------------------------------------------------------------------

def test_the_reader_reads_a_printed_receipt_on_this_machine():
    printed = ["CORNER MARKET", "11/20/2026  09:14", "", "Whole milk 1 gal  2 x 3.49   6.98", "", "TAX   0.42",
               "TOTAL   7.40", "CASH   10.00"]
    read = receipts.LocalReader().analyze(receipts.normalized_image(photo(printed)), pick=False)
    assert read["reader"] == receipts.READER and read["picked"] is None and read["width"] == 900
    fields = receipts.draft_fields(read)["fields"]
    assert (fields["merchant"], fields["date"], fields["total_cents"], fields["tax_cents"]) == (
        "CORNER MARKET", "2026-11-20", 740, 42)
    assert fields["items"] == [{"description": "Whole milk 1 gal", "total_cents": 698, "quantity": "2"}]


def test_a_blank_photo_is_unreadable_and_reader_errors_never_pass_text_on(monkeypatch):
    with pytest.raises(receipts.ScanFailure, match="receipt_unreadable"):
        receipts.LocalReader().analyze(receipts.normalized_image(image_bytes()), pick=False)

    def broken(image):
        raise RuntimeError("HILL PHARMACY 4111 1111 1111 1111")

    monkeypatch.setattr(receipts.LocalReader, "engine", classmethod(lambda cls: broken))
    with pytest.raises(receipts.ScanFailure) as failed:
        receipts.LocalReader().analyze(receipts.normalized_image(image_bytes()))
    assert failed.value.reason == "receipt_reader_unavailable" and failed.value.__cause__ is None
    assert "HILL" not in str(failed.value)


def test_the_reader_is_off_only_when_its_package_is_missing(monkeypatch):
    assert isinstance(receipts.reader_from_env(), receipts.LocalReader)
    monkeypatch.setitem(sys.modules, "rapidocr", None)  # import fails
    assert receipts.reader_from_env() is None


def test_local_photos_are_never_overwritten_and_keys_are_checked(tmp_path):
    images = receipts.LocalImages(tmp_path / "photos")
    images.put("bill_1", b"one")
    assert images.get("bill_1") == b"one"
    with pytest.raises(FileExistsError):
        images.put("bill_1", b"two")
    with pytest.raises(ValueError):
        images.put("../outside", b"x")
    images.delete("bill_1")
    images.delete("bill_1")  # already gone is fine
    assert not (tmp_path / "photos" / "bill_1.jpg").exists()
