"""Validated public Fiskistofa landings for an inclusive interval.

The public landing index supplies IDs, names, locations and gear. Its bulk Excel
export supplies species and ungutted kg, without landing IDs. For multiple
landings on a vessel-day we use the vessel's public fishing-year breakdown.
Never guess which landing a species line belongs to and never return a partial
period. Caller replaces the full requested interval on success.
"""
from __future__ import annotations

import calendar
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import logging
import os
from pathlib import Path
import tempfile
import time

import requests


_ENDPOINT = "https://gogn.fiskistofa.is/api/graphql"
_PAGE_SIZE = 200
_LOG = logging.getLogger(__name__)
_INDEX = """query LandanirEftirHofnum($filters: LandanirHofnFilters!, $request: TableRequestInput!) {
  landanirEftirHofnum(filters: $filters, request: $request) {
    total rows { landingNumber komunr date harbor vesselName vesselNumber operatorClass gear status }
  }
}"""
_LINES = """query LandanirEftirHofnumExport($filters: LandanirHofnFilters!, $mode: LandanirExcelMode!) {
  landanirEftirHofnumExport(filters: $filters, mode: $mode) {
    date vesselNumber vesselName species ungutted toQuota
  }
}"""
_COUNT = """query LandanirEftirHofnumExportCount($filters: LandanirHofnFilters!, $mode: LandanirExcelMode!) {
  landanirEftirHofnumExportCount(filters: $filters, mode: $mode)
}"""
_DETAIL = """query VesselAflayfirlitLandanir($input: VesselQueryInput!) {
  vesselAflayfirlitLandanir(input: $input) {
    komunr date harbor species isByproduct ungutted toQuota
  }
}"""


class LandingDataError(ValueError):
    """Incomplete, inconsistent or malformed input. Keep the last good snapshot."""


def _require(ok, reason):
    if not ok:
        raise LandingDataError(reason)


def _retry_seconds(response, attempt):
    delay = 70 if response.status_code == 429 else 2 ** (attempt + 1)
    hint = response.headers.get("Retry-After")
    if hint:
        try:
            delay = max(delay, int(hint))
        except ValueError:
            try:
                delay = max(delay, (parsedate_to_datetime(hint) - datetime.now(timezone.utc)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                pass
    return delay


class _PublicData:
    def __init__(self, session):
        self.session = session
        self.detail = {}
        self.gap = max(1.0, float(os.environ.get("FISKISTOFA_LANDING_DELAY", "1.25")))

    def query(self, query, variables, name):
        for attempt in range(4):
            time.sleep(self.gap)
            try:
                response = self.session.post(_ENDPOINT, json={"query": query, "variables": variables},
                                             timeout=(15, 90))
            except (requests.Timeout, requests.ConnectionError) as error:
                if attempt == 3:
                    raise
                _LOG.warning("Retrying %s after %s", name, type(error).__name__)
                time.sleep(2 ** (attempt + 1))
                continue
            if response.status_code in (408, 429, 500, 502, 503, 504) and attempt < 3:
                pause = _retry_seconds(response, attempt)
                _LOG.warning("%s returned %s, retrying in %s s", name, response.status_code, pause)
                time.sleep(pause)
                continue
            response.raise_for_status()
            payload = response.json()
            if payload.get("errors"):
                raise LandingDataError(f"Fiskistofa {name}: {str(payload['errors'][0].get('message'))[:180]}")
            data = (payload.get("data") or {}).get(name)
            _require(data is not None, f"Missing data in {name}")
            return data

    def listings(self, start, end):
        filters = {"dagsFra": start.strftime("%d.%m.%Y"), "dagsTil": end.strftime("%d.%m.%Y")}
        records = []
        total = None
        while total is None or len(records) < total:
            variables = {"filters": filters, "request": {"page": len(records) // _PAGE_SIZE, "pageSize": _PAGE_SIZE}}
            data = self.query(_INDEX, variables, "landanirEftirHofnum")
            if total is None:
                total = data["total"]
                _require(type(total) is int and total >= 0, "Invalid landing count")
            _require(data["total"] == total, f"Landing index changed during fetch {start} to {end}")
            page = data["rows"]
            _require(isinstance(page, list) and len(page) == min(_PAGE_SIZE, total - len(records)),
                     f"Unexpected page size at landing {len(records)} of {total}")
            records.extend(page)
        variables = {"filters": filters, "mode": "SUNDURLIDUN"}
        count = self.query(_COUNT, variables, "landanirEftirHofnumExportCount")
        _require(type(count) is int and count >= 0, f"Invalid species count {start} to {end}")
        export = self.query(_LINES, variables, "landanirEftirHofnumExport") if count else []
        _require(isinstance(export, list) and len(export) == count, f"Species export incomplete {start} to {end}")
        return records, export

    def breakdown(self, ship, day):
        first = day.year if day.month >= 9 else day.year - 1
        period = f"{first % 100:02d}{(first + 1) % 100:02d}"
        key = ship, period
        if key not in self.detail:
            variables = {"input": {"skipnr": ship, "timabil": period, "fyrirspurn": "Landanir", "landhelgi": "i"}}
            rows = self.query(_DETAIL, variables, "vesselAflayfirlitLandanir")
            by_day = defaultdict(list)
            for row in rows:
                if row["ungutted"] and not row["isByproduct"]:
                    by_day[_date(row)].append(row)
            self.detail[key] = by_day
        return self.detail[key].get(day, [])


def _date(record):
    return datetime.strptime(record["date"], "%d.%m.%Y").date()


def _signature(line):
    name, weight = line["species"], line["ungutted"]
    _require(isinstance(name, str) and name.strip() and type(weight) is int and weight > 0,
             f"Invalid species or weight {name!r}, {weight!r}")
    return name, weight, line["toQuota"] or 0


def _join(source, start, end):
    index, export = source.listings(start, end)
    by_day = defaultdict(list)
    raw = defaultdict(list)
    ids = set()
    for row in index:
        number = str(row["landingNumber"])
        day = _date(row)
        ship = str(row["vesselNumber"])
        _require(start <= day <= end and ship.isdigit() and number.isdigit() and number not in ids,
                 f"Duplicate or invalid landing {number} on {day}")
        ids.add(number)
        by_day[ship, day].append(row)
    for line in export:
        key = str(line["vesselNumber"]), _date(line)
        _require(key in by_day, f"No landing for exported vessel and day {key}")
        raw[key].append(line)

    output = []
    missing = whales = 0
    for (ship, day), landings in by_day.items():
        lines = raw.get((ship, day), [])
        if not lines:
            missing += len(landings)
            continue
        context = f"{ship} on {day}"
        _require({line["vesselName"] for line in lines} == {r["vesselName"] for r in landings},
                 f"Inconsistent ship name for {context}")
        # Whale catches are reported in individuals, never add them to kg.
        if any(line["species"] == "Langreyður" for line in lines) or any(
                r["operatorClass"] == "Hvalveiðiskip" for r in landings):
            _require(all(line["species"] in ("Langreyður", "Hrefna") for line in lines)
                     and len(lines) == len(landings), f"Unexpected whale record for {context}")
            whales += len(landings)
            continue
        expected = Counter(map(_signature, lines))
        if len(landings) == 1:
            split = {str(landings[0]["komunr"]): lines}
        else:
            # Gear labels can differ between exports. Join using IDs, never by order or gear.
            lookup = {str(row["komunr"]): row for row in landings}
            _require(len(lookup) == len(landings), f"Duplicate arrival ID for {context}")
            split = defaultdict(list)
            for line in source.breakdown(ship, day):
                arrival = str(line["komunr"])
                _require(arrival in lookup, f"Unlisted arrival {arrival} for {context}")
                # The listing sometimes adds ' - 1' to the harbour name (e.g. Reykhólar).
                _require(line["harbor"].removesuffix(" - 1") == lookup[arrival]["harbor"].removesuffix(" - 1"),
                         f"Port mismatch on arrival {arrival}")
                split[arrival].append(line)
        actual = Counter()
        for rec in landings:
            matches = split.get(str(rec["komunr"]), [])
            if not matches:
                missing += 1
                continue
            _require(rec["status"] == 1 and rec["harbor"] and rec["vesselName"] and rec["gear"],
                     f"Incomplete listing for landing {rec['landingNumber']}")
            actual.update(map(_signature, matches))
            values = [[item["species"], item["ungutted"]] for item in matches]
            _require(len({x[0] for x in values}) == len(values), f"Repeated species for {context}")
            output.append([str(rec["landingNumber"]), day.isoformat(), ship, rec["vesselName"], "",
                           rec["harbor"], rec["gear"], rec["operatorClass"] or "Óflokkað", values])
        _require(actual == expected, f"Export and landing breakdown do not reconcile for {context}")
    _require(len(output) + missing + whales == len(index), f"Coverage mismatch {start} to {end}")
    return {"rows": output, "total": len(index), "matchedLandings": len(output),
            "recordedUnweighedOrMissing": missing, "excludedWhaleCount": whales}


def _serialize(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _month(source, start, end, directory, hour):
    # Persist only validated complete periods. A failed fetch cannot poison subsequent retries.
    path = directory / f"landings-v1-{start}-{end}.json"
    if path.is_file():
        try:
            cached = json.loads(path.read_bytes())
            if cached["utcHour"] == hour and cached["digest"] == hashlib.sha256(_serialize(cached["result"])).hexdigest():
                return cached["result"]
        except (KeyError, TypeError, ValueError):
            _LOG.warning("Skipping damaged landing cache %s", path.name)
    result = _join(source, start, end)
    blob = _serialize({"utcHour": hour, "digest": hashlib.sha256(_serialize(result)).hexdigest(), "result": result})
    with tempfile.NamedTemporaryFile(dir=directory, prefix="landings-", suffix=".tmp", delete=False) as stream:
        temp = Path(stream.name)
        stream.write(blob)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return result


def fetch_landings(start: date, end: date, cache_dir: Path) -> dict:
    """Fetch inclusive dates in month-sized batches, returning rows and four coverage counters.

    The caller supplies a local nonsynced cache directory. Repeats within the same UTC hour use
    validated snapshots. Use a different cache directory to re-fetch sooner. Set
    FISKISTOFA_LANDING_DELAY (seconds) to increase the gap between requests.
    """
    if type(start) is not date or type(end) is not date or end < start:
        raise ValueError("Expected date objects with start <= end")
    directory = Path(cache_dir).resolve()
    if any(part.lower().startswith("onedrive") for part in directory.parts):
        raise ValueError("Use a nonsynced cache directory outside OneDrive")
    directory.mkdir(parents=True, exist_ok=True)
    hour = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H")
    counters = ("total", "matchedLandings", "recordedUnweighedOrMissing", "excludedWhaleCount")
    result = {key: 0 for key in counters}
    result["rows"] = []
    with requests.Session() as session:
        session.headers["User-Agent"] = "BlaaHagkerfid/1.0 (gagnarannsoknir; public fisheries statistics)"
        source = _PublicData(session)
        first = start
        while first <= end:
            last = min(end, first.replace(day=calendar.monthrange(first.year, first.month)[1]))
            part = _month(source, first, last, directory, hour)
            result["rows"].extend(part["rows"])
            for key in counters:
                result[key] += part[key]
            if last == end:
                break
            first = last + timedelta(days=1)
    result["rows"].sort(key=lambda row: (row[1], row[0]), reverse=True)
    _require(len({row[0] for row in result["rows"]}) == len(result["rows"]) == result["matchedLandings"],
             "Duplicate landing across periods")
    _require(result["total"] == sum(result[key] for key in counters[1:]), "Inconsistent landing coverage")
    return result
