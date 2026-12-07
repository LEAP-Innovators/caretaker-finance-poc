"""Reading a bill photo with the Azure prebuilt receipt model, and keeping the photo private.

Reading never saves a bill: it returns a draft that a person checks, and app/receipts saves it. No raw OCR text is kept.
"""

from __future__ import annotations

import io
import os
import re
import threading
from pathlib import Path
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Protocol

from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.core.credentials import AzureKeyCredential
from azure.core.exceptions import HttpResponseError, ServiceRequestError
from azure.core.pipeline.policies import RetryPolicy
from azure.core.rest import HttpRequest
from PIL import Image, ImageDraw, ImageOps, UnidentifiedImageError

MAX_IMAGE_BYTES = 4_000_000
MAX_PIXELS = 25_000_000

#: The most receipt lines a draft carries.
MAX_ITEMS = 50
# Conservative: even a non-Luhn 13-19 digit sequence must not survive in an image.
PAN = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
LAST4 = re.compile(r"(?:ending(?:\s+in)?|last\s*(?:four|4)|[*xX•]{2,})[\s:*-]*(\d{4})(?!\d)", re.I)


class ScanFailure(Exception):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class SubmitUncertain(Exception):
    """The photo was sent but no answer came back: Azure may be reading it. Sending it again could be billed twice."""


class OperationLost(Exception):
    """Azure no longer knows the reading (its results last 24 hours). Whether it was read cannot be known now."""


class ReaderBusy(Exception):
    """Azure could not be asked just now. Asking again later is free."""


#: Azure's ID for one reading: what submit returns and result takes. Never a URL or a key.
OPERATION_ID = re.compile(r"[A-Za-z0-9-]{1,128}")
_OPERATION_LOCATION = re.compile(r"/analyzeResults/([A-Za-z0-9-]{1,128})(?:\?|$)")
API_VERSION = "2024-11-30"


class Reader(Protocol):
    def analyze(self, image: bytes) -> dict: ...

    # Background reading: send once, then ask about it as often as needed.
    def submit(self, image: bytes) -> str: ...
    def result(self, operation: str) -> dict | None: ...


class Images(Protocol):
    def put(self, key: str, image: bytes) -> None: ...
    def get(self, key: str) -> bytes: ...
    def delete(self, key: str) -> None: ...


def normalized_image(data: bytes) -> bytes:
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ScanFailure("receipt_too_large")
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in {"JPEG", "PNG"} or getattr(image, "n_frames", 1) != 1:
                raise ScanFailure("receipt_image_only")
            if image.width * image.height > MAX_PIXELS or min(image.size) < 50:
                raise ScanFailure("receipt_dimensions")
            clean = ImageOps.exif_transpose(image).convert("RGB")
            # A fresh encode discards EXIF/GPS and other embedded metadata.
            buffer = io.BytesIO()
            clean.save(buffer, "JPEG", quality=90)
            if buffer.tell() > MAX_IMAGE_BYTES:
                raise ScanFailure("receipt_too_large")
            return buffer.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise ScanFailure("receipt_image_only") from error


def private_image(image: bytes, result: dict) -> bytes:
    """Redact lines with possible full card numbers, before the photo is stored.

    Fail closed if detected sensitive text has no usable image coordinates.
    Detection is OCR-dependent; do not claim this proves every PAN was detected.
    """
    pages = result.get("pages", [])
    lines = [line for page in pages for line in page.get("lines", [])]
    content = str(result.get("content", ""))
    sensitive = [match.group() for match in PAN.finditer(content)]
    for text in sensitive:
        if not any(text in line.get("content", "") for line in lines):
            raise ScanFailure("receipt_redaction_needed")
    with Image.open(io.BytesIO(image)) as picture:
        draw = ImageDraw.Draw(picture)
        for page in pages:
            for line in page.get("lines", []):
                if not PAN.search(line.get("content", "")):
                    continue
                polygon = line.get("polygon", [])
                width, height = page.get("width", 0), page.get("height", 0)
                if len(polygon) != 8 or width <= 0 or height <= 0:
                    raise ScanFailure("receipt_redaction_needed")
                xs = [polygon[i] / width * picture.width for i in range(0, 8, 2)]
                ys = [polygon[i] / height * picture.height for i in range(1, 8, 2)]
                if any(x < 0 or x > picture.width for x in xs) or any(
                    y < 0 or y > picture.height for y in ys
                ):
                    raise ScanFailure("receipt_redaction_needed")
                draw.rectangle((min(xs) - 3, min(ys) - 3, max(xs) + 3, max(ys) + 3), fill="black")
        buffer = io.BytesIO()
        picture.save(buffer, "JPEG", quality=90)
        return buffer.getvalue()


def cents(field: dict) -> int | None:
    value = field.get("valueCurrency", {}).get("amount", field.get("valueNumber"))
    if value is None:
        return None
    try:
        amount = Decimal(str(value)) * 100
        if (
            not amount.is_finite()
            or amount < 0
            or amount > 10**13
            or amount != amount.to_integral()
        ):
            return None
        return int(amount)
    except InvalidOperation:
        return None


#: The values a person may want to find on the photo. Card details are left out: their line may be blacked out, and a
#: box would only point at it.
PLACED = (("merchant", "MerchantName"), ("date", "TransactionDate"), ("total_cents", "Total"), ("tax_cents", "TotalTax"))


def place(field: dict, page: dict | None) -> list[float] | None:
    """Where on the photo a value was read: [left, top, width, height] as parts of the page (0 to 1), around every
    region the reader names for it. None when the reader gives no usable box, so the screen shows none rather than a
    wrong one."""
    if not page:
        return None
    try:
        width, height = float(page.get("width", 0)), float(page.get("height", 0))
        xs, ys = [], []
        for region in field.get("boundingRegions") or []:
            polygon = [float(number) for number in region.get("polygon") or []]
            if region.get("pageNumber") != 1 or len(polygon) < 8 or len(polygon) % 2:
                return None
            xs += polygon[0::2]
            ys += polygon[1::2]
    except (TypeError, ValueError, AttributeError):
        return None
    if not xs or width <= 0 or height <= 0:
        return None
    left, top, right, bottom = min(xs) / width, min(ys) / height, max(xs) / width, max(ys) / height
    # A reader's box may stray a hair past the edge; further than that it is not this photo.
    if min(left, top) < -0.01 or max(right, bottom) > 1.01 or right <= left or bottom <= top:
        return None
    left, top, right, bottom = max(left, 0.0), max(top, 0.0), min(right, 1.0), min(bottom, 1.0)
    return [round(left, 4), round(top, 4), round(right - left, 4), round(bottom - top, 4)]


def places(result: dict, values: dict) -> dict:
    """Boxes for the values that were kept, by the same keys; a dropped value gets none. One photo is one page."""
    pages = result.get("pages") or []
    page = pages[0] if len(pages) == 1 and pages[0].get("pageNumber", 1) == 1 else None
    fields = result["documents"][0].get("fields", {})
    found = {key: box for key, name in PLACED if values.get(key) is not None and (box := place(fields.get(name, {}), page))}
    entries = fields.get("Items", {}).get("valueArray", [])[:MAX_ITEMS]
    lines = [place(entry, page) for entry in entries]
    if any(lines):
        found["items"] = lines
    return found


def draft_fields(result: dict, vendors: list[dict] | None = None) -> dict:
    """The draft a person checks. With [vendors] (a list of known shops), a merchant that matches exactly one of them
    is suggested as vendor_id; without, the draft carries no vendor_id and does not flag it."""
    documents = result.get("documents", [])
    if len(documents) != 1:
        raise ScanFailure("receipt_one_at_a_time")
    fields = documents[0].get("fields", {})
    values: dict = {}
    confidence: dict = {}
    for key, name in [
        ("merchant", "MerchantName"),
        ("date", "TransactionDate"),
        ("total_cents", "Total"),
        ("tax_cents", "TotalTax"),
    ]:
        field = fields.get(name, {})
        value = (
            cents(field)
            if key.endswith("_cents")
            else field.get("valueString", field.get("valueDate"))
        )
        if key == "date" and value:
            try:
                value = date.fromisoformat(value).isoformat()
            except (ValueError, TypeError):
                value = None
        if isinstance(value, str):
            value = PAN.sub("[redacted]", value)[:200]
        values[key] = value
        confidence[key] = field.get("confidence", 0)
    currency = fields.get("Total", {}).get("valueCurrency", {}).get("currencyCode")
    # The app records USD only. A symbol alone is not enough to infer USD.
    values["currency"] = currency
    payments = fields.get("Payments", {}).get("valueArray", [])  # vocabulary-ok: the reader's field name
    method = None
    if len(payments) == 1:
        text = str(
            payments[0].get("valueObject", {}).get("Method", {}).get("valueString", "")
        ).lower()
        method = (
            "cash"
            if text == "cash"
            else "card"
            if any(
                word in text for word in ("card", "visa", "mastercard", "amex", "debit", "credit")
            )
            else None
        )
    values["payment_method"] = method
    values["items"] = _items(fields)
    # Last four is a pattern-derived suggestion, never provider confidence.
    matches = set(LAST4.findall(PAN.sub("[redacted]", str(result.get("content", "")))))
    values["card_last_four"] = (
        next(iter(matches)) if method == "card" and len(matches) == 1 else None
    )

    def normalize(text):
        return re.sub(r"[^\w]", "", (text or "").casefold())

    if vendors is not None:
        matched = [
            vendor
            for vendor in vendors
            if values["merchant"] and normalize(vendor["name"]) == normalize(values["merchant"])
        ]
        values["vendor_id"] = str(matched[0]["id"]) if len(matched) == 1 else None
    # Only what was read with doubt is flagged, so a flag still means
    # something: a field left empty is plain to see, not uncertain.
    uncertain = [
        key
        for key in ("merchant", "date", "total_cents", "tax_cents")
        if values[key] is not None and confidence[key] < 0.85
    ]
    # Read by pattern rather than by the model: worth a look when suggested.
    uncertain.extend(key for key in ("payment_method", "card_last_four") if values[key])
    if vendors is not None and values["merchant"] and values["vendor_id"] is None:
        uncertain.append("vendor_id")
    # US only: no currency code reads as dollars; a foreign one needs a person's check.
    if currency not in (None, "USD"):
        uncertain.append("currency")
    return {"fields": values, "confidence": confidence, "needs_review": uncertain, "places": places(result, values)}


def _items(fields: dict) -> list[dict]:
    """The bill's lines, so a bill for several things (groceries and pharmacy on one Walmart bill) gets a category
    per item rather than one category for all of it."""
    lines = []
    for entry in fields.get("Items", {}).get("valueArray", [])[:MAX_ITEMS]:
        item = entry.get("valueObject", {})
        description = item.get("Description", {}).get("valueString")
        quantity = item.get("Quantity", {}).get("valueNumber")
        lines.append(
            {
                "description": PAN.sub("[redacted]", description)[:120]
                if isinstance(description, str)
                else None,
                "total_cents": cents(item.get("TotalPrice", {})),
                "quantity": str(quantity)
                if isinstance(quantity, (int, float)) and 0 < quantity < 10**9
                else None,
            }
        )
    return lines


class ReceiptPollingRetry(RetryPolicy):
    """Recover a throttled result read without resubmitting a billable analysis."""

    def __init__(self):
        super().__init__(retry_total=2, retry_status=2, retry_connect=0, retry_read=0)

    def is_retry(self, settings, response):
        if response.http_request.method != "GET" or response.http_response.status_code != 429:
            return False
        # A longer provider delay belongs in the normal manual retry flow;
        # never leave a person waiting behind a long Retry-After sleep.
        delay = self.get_retry_after(response)
        if delay is not None and delay > 5:
            return False
        return super().is_retry(settings, response)


class AzureReader:
    """Reads with an API key (or an Azure credential object, for later hosting)."""

    def __init__(self, endpoint: str, key: str | None, credential=None, transport=None):
        if not endpoint.startswith("https://"):
            raise ValueError("Receipt endpoint must use HTTPS")
        if (key is None) == (credential is None):
            raise ValueError("Receipt reading needs exactly one of a key or a credential")
        options = {"transport": transport} if transport is not None else {}  # a test's stand-in for Azure
        self.client = DocumentIntelligenceClient(
            endpoint,
            credential if credential is not None else AzureKeyCredential(key),
            api_version=API_VERSION,
            retry_policy=ReceiptPollingRetry(),
            connection_timeout=5,
            read_timeout=15,
            **options,
        )

    def submit(self, image: bytes) -> str:
        """Sends the photo to be read and returns Azure's operation ID at once, without waiting. The one billable call:
        the caller saves the ID before anything waits on it, so the photo is never sent twice."""
        location = {}

        def seen(response):
            if response.http_request.method == "POST":
                location["value"] = response.http_response.headers.get("Operation-Location") or ""

        try:
            self.client.begin_analyze_document(
                "prebuilt-receipt",
                body=io.BytesIO(image),
                content_type="application/octet-stream",
                logging_enable=False,
                polling=False,
                raw_response_hook=seen,
            )
        except (HttpResponseError, ServiceRequestError):
            # Azure refused it, or it never left: nothing is being read, so sending it again is safe.
            raise ScanFailure("receipt_reader_unavailable") from None
        except Exception:
            # Sent, but no answer: Azure may be reading it. Provider text never leaves this method.
            raise SubmitUncertain() from None
        found = _OPERATION_LOCATION.search(location.get("value", ""))
        if not found:
            raise SubmitUncertain()
        return found.group(1)

    def result(self, operation: str) -> dict | None:
        """Azure's reading of [operation], or None while it is still reading. Asking costs nothing."""
        if not OPERATION_ID.fullmatch(operation):
            raise ValueError("Not an Azure operation ID")
        request = HttpRequest(
            "GET",
            f"/documentModels/prebuilt-receipt/analyzeResults/{operation}",
            params={"api-version": API_VERSION},
        )
        try:
            response = self.client.send_request(request, logging_enable=False)
            status, body = response.status_code, (response.json() if response.status_code == 200 else None)
        except Exception:
            raise ReaderBusy() from None
        if status == 404:
            raise OperationLost()
        if status != 200 or not isinstance(body, dict):
            raise ReaderBusy()
        state = body.get("status")
        if state in ("notStarted", "running"):
            return None
        if state == "succeeded" and isinstance(body.get("analyzeResult"), dict):
            return body["analyzeResult"]
        raise ScanFailure("receipt_reader_unavailable")

    def analyze(self, image: bytes) -> dict:
        try:
            poller = self.client.begin_analyze_document(
                "prebuilt-receipt",
                body=io.BytesIO(image),
                content_type="application/octet-stream",
                logging_enable=False,
                polling_interval=1,
            )
            return poller.result(timeout=60).as_dict()
        except Exception:
            # Provider exception strings may include document contents/URLs.
            raise ScanFailure("receipt_reader_unavailable") from None


class LocalImages:
    """Private photo storage on this machine, under data/photos (git-ignored). Keys are file names the app makes."""

    def __init__(self, folder: str | os.PathLike = "data/photos"):
        self.folder = Path(folder)

    def _path(self, key: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", key):
            raise ValueError("Not a photo key")
        return self.folder / f"{key}.jpg"

    def put(self, key: str, image: bytes) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self._path(key)
        part = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.part")
        part.write_bytes(image)  # written in full first, so a stopped write never leaves half a photo under the key
        try:
            os.link(part, path)  # never overwrite a kept photo
        except FileExistsError:
            if path.read_bytes() != image:  # the same step tried again writes the same photo: fine
                raise
        finally:
            part.unlink(missing_ok=True)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)


def reader_from_env() -> AzureReader | None:
    """The Azure reader from AZURE_DI_ENDPOINT and AZURE_DI_KEY in the environment, or None when either is missing,
    so the app still runs on saved drafts (seed/drafts) without Azure."""
    endpoint = os.environ.get("AZURE_DI_ENDPOINT", "").strip()
    key = os.environ.get("AZURE_DI_KEY", "").strip()
    return AzureReader(endpoint, key) if endpoint and key else None
