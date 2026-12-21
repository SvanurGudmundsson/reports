"""Daily, restartable downloads of Fiskistofa's domestic, fishing-year quotas.

Source and unit notes: https://gogn.fiskistofa.is/veidar/aflastada/aflastodulisti
Stock coverage: https://gogn.fiskistofa.is/veidar/aflaupplysingar/heildaraflamarksstada
"""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import tempfile
import time

import requests


_URL = "https://gogn.fiskistofa.is/api/graphql"
_AGENT = "BlaaHagkerfid/1.0 (gagnarannsoknir; public vessel statistics)"
# Fiskistofa publishes the vessel table in kg except these stocks in tonnes.
# The separate national table (HEILD) is in whole tonnes for every stock.
_TONNE_STOCKS = {30, 31, 34, 38, 39}
_FIELDS = ("uthlutun", "serUthlutun", "milliAra", "milliSkipa", "aflamark", "afli", "stada")
_QUERIES = {
    "periods": "query Periods { periods { value startDate endDate } }",
    "aflamarkSpecies": "query AflamarkSpecies { aflamarkSpecies { value label } }",
    "heildaraflamarksstada": """query Heildaraflamarksstada($timabil: String!) {
        heildaraflamarksstada(tegund: HEILD, timabil: $timabil) {
            kvotategund heiti uthlutun aflamark afli
        }
    }""",
    "kvotategundAlmanaksar": """query KvotategundAlmanaksar($fteg: Int!, $timabil: String!) {
        kvotategundAlmanaksar(fteg: $fteg, timabil: $timabil)
    }""",
    "aflastodulisti": """query Aflastodulisti($fteg: Int!, $timabil: String!) {
        aflastodulisti(fteg: $fteg, timabil: $timabil) {
            skipnr vesselName uthlutun serUthlutun milliAra milliSkipa aflamark afli stada
        }
    }""",
}


def _request(session, key, params):
    """Fetch one public table at a time, respecting server retry instructions."""
    for attempt in range(4):
        time.sleep(1.05)
        try:
            response = session.post(_URL, json={"query": _QUERIES[key], "variables": params},
                                    timeout=(15, 60))
            if response.status_code in (408, 429, 500, 502, 503, 504) and attempt < 3:
                retry = response.headers.get("Retry-After", "")
                delay = 65 if response.status_code == 429 else 5 * 2**attempt
                time.sleep(max(delay, int(retry)) if retry.isdigit() else delay)
                continue
            response.raise_for_status()
            body = response.json()
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.JSONDecodeError):
            if attempt == 3:
                raise
            time.sleep(5 * 2**attempt)
            continue
        if body.get("errors") or (body.get("data") or {}).get(key) is None:
            raise ValueError(f"Fiskistofa returned incomplete {key} for {params}")
        return body["data"][key]


def _store(path, value):
    """Keep only the latest response per period/stock. Interrupted writes are safe."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w",
                                     encoding="utf-8") as tmp:
        temp = Path(tmp.name)
        try:
            json.dump(value, tmp, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            tmp.close()
            os.replace(temp, path)
        finally:
            tmp.close()
            temp.unlink(missing_ok=True)


def _quota_rows(stock, records):
    code = int(stock["kvotategund"])
    scale = 1000 if code in _TONNE_STOCKS else 1
    rows, seen = [], set()
    for record in records:
        vessel = str(record["skipnr"])
        name = record["vesselName"]
        if not vessel.isdigit() or not name or vessel in seen:
            raise ValueError(f"Missing or duplicate vessel for stock {code}: {vessel}")
        seen.add(vessel)
        if any(type(record[field]) is not int for field in _FIELDS):
            raise ValueError(f"Unexpected weight for stock {code}, vessel {vessel}")
        weights = [record[field] * scale for field in _FIELDS]
        # Use the reported authorization directly. It may be floored at zero.
        if weights[4] - weights[5] != weights[6]:
            raise ValueError(f"Invalid balance for stock {code}, vessel {vessel}")
        rows.append([str(code), vessel, name, "", *weights])

    # The national catch can lag the live vessel catch. Compare the two
    # authorization columns instead, allowing rounding and minor corrections.
    if not rows and any(stock[field] for field in ("uthlutun", "aflamark", "afli")):
        raise ValueError(f"Missing vessel list for stock {code}")
    for field, index in (("uthlutun", 4), ("aflamark", 8)):
        expected = stock[field] * 1000
        actual = sum(row[index] for row in rows)
        if abs(actual - expected) > max(1000, abs(expected) * 0.005):
            raise ValueError(f"Unexpected {field} for stock {code}: {actual} vs {expected} kg")
    return rows


def fetch_quota(year: int, asof: dt.date, cache_dir: Path) -> dict:
    """Return a single fishing year, with blank operator names and weights in kg.

    year is the calendar year in which the fishing year starts. asof is the
    date of retrieval in Iceland (UTC). The API has no historical as-of filter.
    The returned asOf is capped at the period end for joining vessel histories.
    Separate snapshots by date, retaining each stock's latest response only.
    """
    if isinstance(asof, dt.datetime):
        asof = asof.date()
    start, end = dt.date(year, 9, 1), dt.date(year + 1, 8, 31)
    if asof < start:
        raise ValueError(f"Fishing year {year} has not started on {asof}")
    cache = Path(cache_dir).resolve() / "quota-v1"
    if any(part.casefold().startswith("onedrive") for part in cache.parts):
        raise ValueError("Use an unsynced local directory for quota caches")
    cache.mkdir(parents=True, exist_ok=True)

    with requests.Session() as session:
        session.headers["User-Agent"] = _AGENT

        def get(key, *, check=None, **params):
            stem = "-".join([key, *(str(value) for value in params.values())])
            path = cache / (stem + ".json")
            # Calendar year versus fishing year is a property of a specific
            # stock and period. Recheck weekly and on each unseen combination.
            ttl = 7 if key == "kvotategundAlmanaksar" else 1
            if path.exists():
                try:
                    saved = json.loads(path.read_text("utf-8"))
                    age = (asof - dt.date.fromisoformat(saved["date"])).days
                    if 0 <= age < ttl:
                        return check(saved["data"]) if check else saved["data"]
                except (KeyError, TypeError, ValueError):
                    pass
            result = _request(session, key, params)
            if key == "kvotategundAlmanaksar":
                if type(result) is not bool:
                    raise ValueError(f"Unexpected calendar type for {stem}")
            elif not isinstance(result, list) or (not result and key != "aflastodulisti"):
                raise ValueError(f"Invalid table for {stem}")
            checked = check(result) if check else result
            _store(path, {"date": asof.isoformat(), "data": result})
            return checked

        periods = [p["value"] for p in get("periods")
                   if p["startDate"] == start.strftime("%d.%m.%Y")
                   and p["endDate"] == end.strftime("%d.%m.%Y")]
        if len(periods) != 1 or not str(periods[0]).isdigit():
            raise ValueError(f"Unknown fishing year starting {year}")
        period = str(periods[0])
        labels = {str(s["value"]): s["label"] for s in get("aflamarkSpecies")}
        species, quota, seen = {}, [], set()
        for stock in get("heildaraflamarksstada", timabil=period):
            code = int(stock["kvotategund"])
            if code == 0:  # Þorskígildi is a derived total, never a separate stock.
                continue
            if code in seen:
                raise ValueError(f"Duplicate stock {code} for {period}")
            seen.add(code)
            if get("kvotategundAlmanaksar", timabil=period, fteg=code):
                continue
            rows = get("aflastodulisti", timabil=period, fteg=code,
                       check=lambda records: _quota_rows(stock, records))
            if rows:
                species[str(code)] = labels.get(str(code)) or stock["heiti"]
                quota.extend(rows)
        if "1" not in species:
            raise ValueError(f"Missing domestic cod quotas for {period}")
        return {"species": species, "quota": quota, "asOf": min(asof, end).isoformat()}
