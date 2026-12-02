"""The reading core, without a database or Azure."""
from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest
import requests
from azure.core.pipeline import Pipeline
from azure.core.pipeline.transport import HttpResponse, HttpTransport, RequestsTransport
from azure.core.rest import HttpRequest
from PIL import Image

from app.receipts import reading as receipts


def image_bytes():
    result = io.BytesIO()
    Image.new("RGB", (200, 300), "white").save(result, "PNG")
    return result.getvalue()


def test_free_tier_polling_retries_reads_without_repeating_analysis():
    policy = receipts.ReceiptPollingRetry()
    settings = policy.configure_retries({})

    def response(method, status, delay="1"):
        return SimpleNamespace(
            http_request=SimpleNamespace(method=method),
            http_response=SimpleNamespace(status_code=status, headers={"Retry-After": delay}),
        )

    assert policy.is_retry(settings, response("GET", 429))
    assert not policy.is_retry(settings, response("POST", 429))
    assert not policy.is_retry(settings, response("GET", 503))
    assert not policy.is_retry(settings, response("GET", 401))
    assert not policy.is_retry(settings, response("GET", 429, "30"))
    assert settings["total"] == settings["status"] == 2
    assert settings["connect"] == settings["read"] == 0


def test_polling_retry_transport_recovers_and_stops_after_two_retries():
    class Response(HttpResponse):
        def body(self):
            return b""

    class Transport(HttpTransport):
        def __init__(self, statuses):
            self.statuses = iter(statuses)
            self.calls = 0

        def open(self):
            pass

        def close(self):
            pass

        def __exit__(self, *args):
            self.close()

        def sleep(self, duration):
            assert duration <= 5

        def send(self, request, **kwargs):
            self.calls += 1
            response = Response(request, None)
            response.status_code = next(self.statuses)
            response.headers = {"Retry-After": "1"}
            return response

    for method, statuses, calls, final_status in (
        ("GET", [429, 200], 2, 200),
        ("GET", [429, 429, 429], 3, 429),
        ("POST", [429], 1, 429),
        ("GET", [503], 1, 503),
    ):
        transport = Transport(statuses)
        pipeline = Pipeline(transport=transport, policies=[receipts.ReceiptPollingRetry()])
        reply = pipeline.run(HttpRequest(method, "https://reader.test/result"))
        assert reply.http_response.status_code == final_status
        assert transport.calls == calls


def result():
    return {
        "content": "Hill Pharmacy\nVisa ****1234\nTotal 12.50",
        "pages": [],
        "documents": [
            {
                "fields": {
                    "MerchantName": {"valueString": "Hill Pharmacy", "confidence": 0.95},
                    "TransactionDate": {"valueDate": "2026-10-20", "confidence": 0.92},
                    "Total": {
                        "valueCurrency": {"amount": 12.50, "currencyCode": "USD"},
                        "confidence": 0.99,
                    },
                    "TotalTax": {"valueCurrency": {"amount": 0.50}, "confidence": 0.61},
                    "Payments": {
                        "valueArray": [{"valueObject": {"Method": {"valueString": "Visa"}}}]
                    },
                    "Items": {
                        "valueArray": [
                            {
                                "valueObject": {
                                    "Description": {"valueString": "Ibuprofen 200mg"},
                                    "Quantity": {"valueNumber": 2},
                                    "TotalPrice": {"valueCurrency": {"amount": 8.00}},
                                }
                            },
                            {
                                "valueObject": {
                                    "Description": {"valueString": "Bandages"},
                                    "TotalPrice": {"valueCurrency": {"amount": 4.00}},
                                }
                            },
                        ]
                    },
                },
            }
        ],
    }



def test_extraction_uses_exact_cents_and_distinguishes_heuristic_fields():
    draft = receipts.draft_fields(result(), [])
    assert draft["fields"]["total_cents"] == 1250
    assert draft["fields"]["tax_cents"] == 50
    assert draft["fields"]["card_last_four"] == "1234"
    assert "tax_cents" in draft["needs_review"]
    assert "card_last_four" in draft["needs_review"]
    assert "card_last_four" not in draft["confidence"]


def test_missing_ambiguous_and_foreign_fields_are_not_invented():
    raw = result()
    raw["documents"][0]["fields"]["Total"]["valueCurrency"]["currencyCode"] = "CAD"
    raw["documents"][0]["fields"]["TransactionDate"]["valueDate"] = "not a date"
    raw["content"] += "\nCard ending 5678"
    draft = receipts.draft_fields(raw, [])
    assert draft["fields"]["date"] is None
    assert draft["fields"]["card_last_four"] is None
    assert "currency" in draft["needs_review"]
    assert receipts.cents({"valueNumber": float("nan")}) is None
    assert receipts.cents({"valueNumber": 1.001}) is None


def test_redacts_full_number_on_image_and_never_returns_it_as_a_field():
    raw = result()
    number = "4111 1111 1111 1111"
    raw["content"] = number
    raw["pages"] = [
        {
            "width": 200,
            "height": 300,
            "lines": [
                {"content": number, "polygon": [10, 20, 180, 20, 180, 40, 10, 40]},
            ],
        }
    ]
    photo = receipts.private_image(receipts.normalized_image(image_bytes()), raw)
    with Image.open(io.BytesIO(photo)) as image:
        assert image.getpixel((50, 30))[0] < 10
    assert receipts.draft_fields(raw, [])["fields"]["card_last_four"] is None
    raw["pages"] = []
    with pytest.raises(receipts.ScanFailure, match="receipt_redaction_needed"):
        receipts.private_image(receipts.normalized_image(image_bytes()), raw)


def test_bad_images_and_size_are_refused_without_reading():
    with pytest.raises(receipts.ScanFailure, match="receipt_image_only"):
        receipts.normalized_image(b"not an image")
    with pytest.raises(receipts.ScanFailure, match="receipt_too_large"):
        receipts.normalized_image(b"x" * (receipts.MAX_IMAGE_BYTES + 1))




def test_vendor_matching_is_the_callers():
    """Without a shop list the draft has no vendor_id and does not flag one; with the caller's own list, an exact
    match is suggested."""
    draft = receipts.draft_fields(result())
    assert "vendor_id" not in draft["fields"] and "vendor_id" not in draft["needs_review"]
    listed = receipts.draft_fields(result(), [{"id": "v1", "name": "HILL pharmacy"}])
    assert listed["fields"]["vendor_id"] == "v1"
    unknown = receipts.draft_fields(result(), [{"id": "v2", "name": "Other"}])
    assert unknown["fields"]["vendor_id"] is None and "vendor_id" in unknown["needs_review"]


def test_reader_is_off_without_both_settings(monkeypatch):
    monkeypatch.delenv("AZURE_DI_ENDPOINT", raising=False)
    monkeypatch.setenv("AZURE_DI_KEY", "test-key")
    assert receipts.reader_from_env() is None
    monkeypatch.setenv("AZURE_DI_ENDPOINT", "https://reader.test")
    assert isinstance(receipts.reader_from_env(), receipts.AzureReader)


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


def boxed(page=None, **regions):
    """result() with reader regions: {field name: polygon}; Items as a list of polygons (None for none)."""
    raw = result()
    raw["pages"] = [page or {"pageNumber": 1, "width": 200, "height": 400}]
    fields = raw["documents"][0]["fields"]
    for name, polygon in regions.items():
        if name == "Items":
            for entry, item_polygon in zip(fields["Items"]["valueArray"], polygon):
                if item_polygon:
                    entry["boundingRegions"] = [{"pageNumber": 1, "polygon": item_polygon}]
        else:
            fields[name]["boundingRegions"] = [{"pageNumber": 1, "polygon": polygon}]
    return raw


def test_each_read_value_says_where_it_sits_on_the_photo_as_parts_of_the_page():
    draft = receipts.draft_fields(boxed(
        MerchantName=[20, 40, 120, 40, 120, 60, 20, 60], Total=[100, 360, 180, 360, 180, 380, 100, 380],
        TotalTax=[100, 340, 180, 340, 180, 352, 100, 352], TransactionDate=[20, 80, 80, 80, 80, 92, 20, 92],
        Items=[[20, 200, 180, 200, 180, 220, 20, 220], None]), [])
    assert draft["places"] == {
        "merchant": [0.1, 0.1, 0.5, 0.05], "date": [0.1, 0.2, 0.3, 0.03], "total_cents": [0.5, 0.9, 0.4, 0.05],
        "tax_cents": [0.5, 0.85, 0.4, 0.03], "items": [[0.1, 0.5, 0.8, 0.05], None]}


def test_a_value_on_two_lines_gets_one_box_around_both():
    raw = boxed()
    raw["documents"][0]["fields"]["MerchantName"]["boundingRegions"] = [
        {"pageNumber": 1, "polygon": [20, 40, 120, 40, 120, 60, 20, 60]},
        {"pageNumber": 1, "polygon": [40, 60, 160, 60, 160, 80, 40, 80]}]
    assert receipts.draft_fields(raw, [])["places"]["merchant"] == [0.1, 0.1, 0.7, 0.1]


def test_card_details_and_dropped_values_get_no_box():
    raw = boxed(MerchantName=[20, 40, 120, 40, 120, 60, 20, 60])
    fields = raw["documents"][0]["fields"]
    fields["Payments"]["valueArray"][0]["boundingRegions"] = [{"pageNumber": 1, "polygon": [20, 300, 180, 300, 180, 320, 20, 320]}]
    fields["Total"] = {"valueCurrency": {"amount": -3}, "confidence": 0.9,  # impossible: dropped, so nothing to point at
                       "boundingRegions": [{"pageNumber": 1, "polygon": [100, 360, 180, 360, 180, 380, 100, 380]}]}
    draft = receipts.draft_fields(raw, [])
    assert draft["fields"]["total_cents"] is None
    assert set(draft["places"]) == {"merchant"}


@pytest.mark.parametrize("change", [
    lambda raw: raw.update(pages=[]),  # no page size: nothing to measure against
    lambda raw: raw.update(pages=[{"pageNumber": 1, "width": 200, "height": 400}, {"pageNumber": 2, "width": 200, "height": 400}]),
    lambda raw: raw["pages"][0].update(width=0),
    lambda raw: raw["documents"][0]["fields"]["MerchantName"]["boundingRegions"][0].update(pageNumber=2),
    lambda raw: raw["documents"][0]["fields"]["MerchantName"]["boundingRegions"][0].update(polygon=[20, 40, 120]),
    lambda raw: raw["documents"][0]["fields"]["MerchantName"]["boundingRegions"][0].update(polygon=[20, 40, 260, 40, 260, 60, 20, 60]),
    lambda raw: raw["documents"][0]["fields"]["MerchantName"]["boundingRegions"][0].update(polygon=[20, 40, 20, 40, 20, 40, 20, 40]),
    lambda raw: raw["documents"][0]["fields"]["MerchantName"]["boundingRegions"][0].update(polygon=["a", 40, 120, 40, 120, 60, 20, 60]),
])
def test_a_box_that_does_not_fit_the_photo_is_left_out_rather_than_drawn_wrong(change):
    raw = boxed(MerchantName=[20, 40, 120, 40, 120, 60, 20, 60])
    change(raw)
    assert "merchant" not in receipts.draft_fields(raw, [])["places"]


def test_a_box_a_hair_past_the_edge_is_kept_inside_the_photo():
    draft = receipts.draft_fields(boxed(MerchantName=[-1, 0, 201, 0, 201, 20, -1, 20]), [])
    assert draft["places"]["merchant"] == [0.0, 0.0, 1.0, 0.05]


# --- Background reading: send once, then ask by Azure's operation ID (app/scan_jobs.py) ----------------------------------

OPERATION = "3f2b1c9a-0000-4000-8000-000000000001"
LOCATION = ("https://reader.test/documentintelligence/documentModels/prebuilt-receipt/analyzeResults/"
            f"{OPERATION}?api-version=2024-11-30")


class FakeAzure(requests.adapters.BaseAdapter):
    """Azure as the real SDK pipeline sees it: each reply is (status, headers, body) or an error to raise."""

    def __init__(self, replies):
        super().__init__()
        self.replies, self.sent = list(replies), []

    def send(self, request, **kwargs):
        self.sent.append((request.method, request.url))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        status, headers, body = reply
        response = requests.Response()
        response.status_code, response.request, response.url = status, request, request.url
        response.headers.update(headers)
        response._content, response._content_consumed = body, True
        response.raw = io.BytesIO(body)
        return response

    def close(self):
        pass


def azure(*replies):
    fake, session = FakeAzure(replies), requests.Session()
    session.mount("https://", fake)
    reader = receipts.AzureReader("https://reader.test", "fictional-key",
                                  transport=RequestsTransport(session=session, session_owner=False))
    return reader, fake


def reply(body, status=200):
    return status, {"Content-Type": "application/json"}, json.dumps(body).encode()


def test_background_reading_sends_once_then_asks_by_azures_operation_id():
    reader, fake = azure(
        (202, {"Operation-Location": LOCATION}, b""),
        reply({"status": "running"}),
        reply({"status": "succeeded", "analyzeResult": result()}),
        reply({"error": {"code": "NotFound"}}, 404),
    )
    assert reader.submit(receipts.normalized_image(image_bytes())) == OPERATION
    assert reader.result(OPERATION) is None
    assert receipts.draft_fields(reader.result(OPERATION))["fields"]["total_cents"] == 1250
    with pytest.raises(receipts.OperationLost):
        reader.result(OPERATION)
    # One billable send; every question after it is a free GET of that one reading.
    assert [method for method, _ in fake.sent] == ["POST", "GET", "GET", "GET"]
    assert all(url.split("?")[0] == LOCATION.split("?")[0] for _, url in fake.sent[1:])


@pytest.mark.parametrize("answer, error", [
    (reply({"error": {"code": "InvalidRequest"}}, 400), receipts.ScanFailure),  # refused: nothing is being read
    (requests.exceptions.ConnectionError("no route"), receipts.ScanFailure),  # never left
    (requests.exceptions.ReadTimeout("no answer"), receipts.SubmitUncertain),  # sent; Azure may be reading it
    ((202, {}, b""), receipts.SubmitUncertain),  # taken, but no ID to ask about it
])
def test_a_send_says_whether_sending_again_is_safe(answer, error):
    reader, fake = azure(answer)
    with pytest.raises(error) as caught:
        reader.submit(receipts.normalized_image(image_bytes()))
    assert "InvalidRequest" not in str(caught.value) and len(fake.sent) == 1


def test_asking_about_a_reading_never_passes_provider_text_on():
    reader, _ = azure(reply({"status": "failed", "error": {"message": "Hill Pharmacy"}}), reply({}, 500),
                      requests.exceptions.ConnectionError("down"))
    with pytest.raises(receipts.ScanFailure) as failed:
        reader.result(OPERATION)
    assert failed.value.reason == "receipt_reader_unavailable"
    for _ in range(2):
        with pytest.raises(receipts.ReaderBusy):
            reader.result(OPERATION)
    with pytest.raises(ValueError):
        reader.result("../documentModels")
