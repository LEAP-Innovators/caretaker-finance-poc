import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
STATEMENT = ROOT / "seed/statements/p_a_2026-11.csv"
PHOTO = ROOT / "seed/photos/demo_walmart_person_a.jpg"


def evaluate(case):
    from app import db
    from app.main import app

    with TemporaryDirectory() as directory:
        root = Path(directory)
        shutil.copytree(ROOT / "seed/drafts", root / "drafts")
        settings = {"PHOTO_DIR": str(root / "photos"),
                    "DRAFT_CACHE": str(root / "drafts"), "READ_CACHE": str(root / "reads"), "ENV_FILE": str(root / "no.env"),
                    "TEMPORAL_ADDRESS": "", "GRAPH_NAME": "", "MODEL": "", "UPSTREAM_MODEL": "", "SKIP_SEED": "0"}
        with (db.scratch_schema("eval"), patch.dict("os.environ", settings),
              TestClient(app, headers={"X-Caller": "s_1"}) as client):
            def upload(data):
                return client.post("/reconcile/statements", data={"person_id": "p_a", "month": "2026-11"},
                                   files={"file": ("statement.csv", data, "text/csv")})

            if case == "E8":
                invalid = (
                    b"wrong,description,amount\n2026-11-01,Shop,-1.00\n",
                    b"x" * 1_000_001,
                    b"date,description,amount\n2026-12-01,Shop,-1.00\n",
                )
                denied = client.post("/reconcile/statements", headers={"X-Caller": "o_1"},
                                     data={"person_id": "p_a", "month": "2026-11"},
                                     files={"file": ("statement.csv", STATEMENT.read_bytes(), "text/csv")})
                outside = client.get("/reconcile/flags", params={"person_id": "p_a"},
                                     headers={"X-Caller": "c_2"})
                passed = all(upload(data).status_code == 422 for data in invalid)
                return passed and denied.status_code == outside.status_code == 403, "invalid CSVs and unauthorized calls refused"

            result = upload(STATEMENT.read_bytes())
            if not result.is_success:
                return False, f"statement import returned {result.status_code}"
            summary = result.json()
            flags = summary["flags"]
            if case == "E5":
                scan = client.post("/receipts/scan", data={"person_id": "p_a"},
                                   files={"photo": (PHOTO.name, PHOTO.read_bytes(), "image/jpeg")})
                draft = scan.json()
                bill = {key: draft[key] for key in ("shop", "bill_date", "total_cents", "tax_cents")}
                bill["items"] = [{**item, "category": item["category"] or "groceries"} for item in draft["items"]]
                save = client.post(f"/receipts/{draft['draft_id']}/save", json=bill)
                # The saved receipt reconciles the waiting transaction by itself; the same month uploaded again adds
                # no transaction twice (the month still holds the statement's lines, once).
                month = client.get("/reconcile/workspace", params={"person_id": "p_a", "month": "2026-11"}).json()
                again = upload(STATEMENT.read_bytes()).json()
                passed = save.is_success and summary["matched"] == 8 and month["matched"] == 9
                passed &= (again["lines"], again["already_in"]) == (0, summary["lines"])
                return passed, (f"{summary['matched']} before receipt, {month['matched']} after; "
                                f"uploaded again: {again['already_in']} already in, {again['lines']} added")
            if case == "E6":
                flag = next((f for f in flags if f["kind"] == "choose_match"), None)
                if not flag or {b["bill_id"] for b in flag["options"]} != {"b_0901", "b_0902"}:
                    return False, "expected both haircut options"
                url = f"/reconcile/flags/{flag['id']}/choose"
                selection = {"bill_id": "b_0901"}
                passed = client.post(url, json=selection).status_code == 200
                passed &= client.post(url, json=selection).status_code == 409
                return passed, "manual choice accepted once"
            passed = any(f["kind"] == "missing_receipt" and f["amount_cents"] == -2310 for f in flags)
            passed &= any(f["kind"] == "amount_mismatch" and f["bill_id"] == "b_0904" for f in flags)
            passed &= any(f["kind"] == "unusual_amount" and f["bill_id"] == "b_0903" for f in flags)
            return passed, "planted missing, mismatch, and unusual flags"
