"""Load all bundled demo statements through the running local application's import API."""
import csv
from pathlib import Path

import requests

BASE = "http://127.0.0.1:8081"
STATEMENTS = Path(__file__).resolve().parents[1] / "seed" / "statements"


def main():
    response = requests.get(f"{BASE}/people", timeout=10)
    response.raise_for_status()
    people = {person["id"]: person for person in response.json()}
    for path in sorted(STATEMENTS.glob("*.csv")):
        person_id, month = path.stem.rsplit("_", 1)
        person = people[person_id]
        headers = {"X-Caller": person["caretaker_id"]}
        params = {"person_id": person_id, "month": month}
        with path.open("rb") as statement:
            result = requests.post(f"{BASE}/reconcile/statements", headers=headers, data=params,
                                   files={"file": (path.name, statement, "text/csv")}, timeout=120)
        result.raise_for_status()
        workspace = requests.get(f"{BASE}/reconcile/workspace", headers=headers, params=params, timeout=30)
        workspace.raise_for_status()
        view = workspace.json()
        with path.open(newline="", encoding="utf-8-sig") as source:
            expected = len(list(csv.DictReader(source)))
        if result.json()["lines"] != expected or view["matched"] != result.json()["matched"]:
            raise RuntimeError(f"Import count mismatch for {path.name}")
        if view["graph"] == "available" and len(view["links"]) != view["matched"]:
            raise RuntimeError(f"Graph count mismatch for {path.name}")
        print(person["name"], month, view["lines"], "lines,", view["matched"], "matched,",
              len(view["flags"]), "open flags", flush=True)


if __name__ == "__main__":
    main()
