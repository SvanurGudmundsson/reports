"""Download published quota transfers from Fiskistofa; retain only priced rows."""
from datetime import datetime, timedelta, date, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import time

import requests

API = "https://gogn.fiskistofa.is/api/graphql"
START = date(2026, 9, 1)
SUMMARY = """query AflamarkVidskiptiSamantekt($input: AflamarkVidskiptiSamantektInput!) {
  aflamarkVidskiptiSamantekt(input: $input) {
    ftegund species count quantity avgPrice minPrice maxPrice value
  }
}"""
DETAIL = """query AflamarkVidskiptiHreyfingar($input: AflamarkVidskiptiHreyfingarInput!, $request: TableRequestInput!) {
  aflamarkVidskiptiHreyfingar(input: $input, request: $request) {
    total rows { id date category quantity price value }
  }
}"""

def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def fetch(session, query, params, key):
    for attempt in range(4):
        time.sleep(1.05)
        try:
            r = session.post(API, json={"query": query, "variables": params}, timeout=(15, 55))
            if r.status_code in (408, 429, 500, 502, 503, 504) and attempt < 3:
                retry = r.headers.get("Retry-After", "")
                wait = 65 if r.status_code == 429 else 5 * 2**attempt
                time.sleep(max(wait, int(retry)) if retry.isdigit() else wait)
                continue
            r.raise_for_status()
            body = r.json()
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.JSONDecodeError):
            if attempt == 3:
                raise
            time.sleep(5 * 2**attempt)
            continue
        check(not body.get("errors") and (body.get("data") or {}).get(key) is not None,
              f"Missing data for {key} {params}")
        return body["data"][key]


def summary(session, period):
    return fetch(session, SUMMARY, {"input": {**period, "faerslutegund": "EKKI_NULLF"}},
                 "aflamarkVidskiptiSamantekt")


def details(session, period, species):
    items = []
    page = 0
    total = None
    while total is None or len(items) < total:
        params = {"input": {**period, "ftegund": species},
                  "request": {"page": page, "pageSize": 200}}
        result = fetch(session, DETAIL, params, "aflamarkVidskiptiHreyfingar")
        if total is None:
            total = result["total"]
        check(result["total"] == total and len(result["rows"]) == min(200, total - len(items)),
              f"Unexpected page size for {species} on page {page}")
        items.extend(result["rows"])
        page += 1
    return items

def verify(rows, expected):
    """Use the observed kg when total value and weighted price both confirm the rows."""
    key = expected["species"]
    check(rows and len(rows) == expected["count"], f"Count mismatch: {key}")
    kg = sum(r[2] for r in rows)
    value = sum(r[4] for r in rows)
    check(abs(value - expected["value"]) < 0.005, f"Value mismatch: {key}")
    check(abs(value / kg - expected["avgPrice"]) < 1e-6, f"Average mismatch: {key}")
    check(min(r[3] for r in rows) == expected["minPrice"] and
          max(r[3] for r in rows) == expected["maxPrice"], f"Price range mismatch: {key}")
    if kg != expected["quantity"]:
        # The Langa summary for Oct 2026 disagrees with its rows (and its own average).
        check(abs(value / expected["avgPrice"] - kg) < 0.01, f"Weight mismatch: {key}")
        print(f"{key}: using {kg} kg from verified rows, summary reports {expected['quantity']}", flush=True)

def dated_rows(raw, first, last):
    check(len({r["id"] for r in raw}) == len(raw), "Repeated page of transfers")
    rows = []
    for item in raw:
        # The period filter can return a prior effective date, e.g. 31 August.
        day = datetime.strptime(item["date"], "%d.%m.%Y").date()
        if not first <= day <= last or item["price"] <= 0:
            continue
        system, kg, price, value = (item[k] for k in ("category", "quantity", "price", "value"))
        check(system in ("A", "K", "?"), f"Unrecognized system {system!r}")
        check(kg > 0 and abs(kg * price - value) <= 0.50001, f"Invalid row amount on {day}")
        rows.append([day.isoformat(), system, kg, price, value])
    return sorted(rows)


def refresh(session, previous, last):
    first = START
    saved = {}
    if previous:
        check(previous["from"] == str(START), "Unexpected start of data")
        prior = date.fromisoformat(previous["through"])
        check(START <= prior <= last, "Invalid previous date")
        first = max(START, min(last - timedelta(days=29), prior + timedelta(days=1)))
        for group in previous["species"]:
            rows = group["rows"]
            check(all(str(START) <= d <= str(prior) and c in ("A", "K", "?") and
                      kg > 0 and p > 0 and abs(kg*p - v) <= 0.50001
                      for d, c, kg, p, v in rows), "Invalid prior row")
            saved[group["id"]] = {"id": group["id"], "name": group["name"],
                                  "rows": [r for r in rows if r[0] < str(first)]}
    # Re-read the period in full to pick up corrections, without duplicating rows.
    period = {"fra": first.strftime("%d.%m.%Y"), "til": last.strftime("%d.%m.%Y")}
    print("Fiskistofa:", first, last, flush=True)
    expected = summary(session, period)
    check(expected and len({s["ftegund"] for s in expected}) == len(expected),
          "Empty or inconsistent summary")
    for item in expected:
        key = item["ftegund"]
        check(type(key) == int and key > 0 and item["species"].strip(), "Invalid species")
        rows = dated_rows(details(session, period, key), first, last)
        verify(rows, item)
        old = saved.get(key, {}).get("rows", [])
        saved[key] = {"id": key, "name": item["species"], "rows": old + rows}
    species = [saved[key] for key in sorted(saved) if saved[key]["rows"]]
    count = sum(len(g["rows"]) for g in species)
    if previous:
        check(count >= 0.9 * sum(len(g["rows"]) for g in previous["species"]),
              "Unexpected drop in priced transfers")
    print(f"Verified {count} positive-price transfers across {len(species)} species", flush=True)
    return {"from": str(START), "through": str(last),
            "checked": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "species": species}


def main(path):
    previous = json.loads(path.read_bytes()) if path.exists() else None
    last = datetime.now(timezone.utc).date() - timedelta(days=1)
    with requests.Session() as session:
        session.headers["User-Agent"] = "BlaaHagkerfid/1.0 (gagnarannsoknir; quota price statistics)"
        dataset = refresh(session, previous, last)
    payload = json.dumps(dataset, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf8")
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(payload)
    os.replace(tmp.name, path)


if __name__ == "__main__":
    main(Path(sys.argv[1]))

