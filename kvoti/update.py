"""Daily validated feed for Gagnarannsóknir. All weights are in kilograms."""
import base64
import calendar
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

import requests
from refresh_landings import fetch_landings, _PublicData
from refresh_quota import fetch_quota

ARCHIVE_START = "2025-01-01"
Date = dt.date
DAY = dt.timedelta(days=1)
HISTORY = """query VesselSkipasaga($skipnr: String!) {
  vesselSkipasaga(skipnr:$skipnr){ validFrom validTo operator{name} }
}"""
CORP = re.compile(r'(?:^|[\s,])(?:e\.?h\.?f|h\.?f|s\.?f|o\.?h\.?f|slf|svf|ses|sveitarf[eé]lag|s\.?l\.?f|s\.?v\.?f|s\.?e\.?s|samvinnufélag|ltd|p/f|as|aps|a/s|gmbh)\.?$', re.I)


def company(name):
    name = " ".join((name or "").strip().split())
    if CORP.search(name) or name.casefold() == "loðnuvinnslan hf. fáskrúðsfirði":
        return name
    return ""


def check(cond, msg):
    if not cond:
        raise ValueError(msg)


def serialize(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def pack(rows):
    return base64.b64encode(gzip.compress(serialize(rows), compresslevel=7, mtime=0)).decode()


def unpack(blob):
    return json.loads(gzip.decompress(base64.b64decode(blob, validate=True)))


def ranges(through):
    y = through.year - (through.month < 9)
    prev = through.replace(year=through.year-1, day=min(through.day, calendar.monthrange(through.year-1, through.month)[1]))
    return [(y, through), (y-1, prev)]


def months(y, end):
    first = Date(y, 9, 1)
    while first <= end:
        last = min(first.replace(day=calendar.monthrange(first.year, first.month)[1]), end)
        yield first, last
        first = last + DAY


def load_data(folder):
    if not (folder / "latest.json").exists():
        return {}, {}
    raw = (folder / "latest.json").read_bytes()
    status = json.loads((folder / "status.json").read_bytes())
    check(hashlib.sha256(raw).hexdigest() == status["sha256"], "Previous snapshot checksum mismatch")
    wire = json.loads(raw)
    check(wire["version"] == 1, "Unsupported data format")
    for group in ("months", "quotas"):
        for item in wire[group].values():
            item["rows"] = unpack(item["rows"])
    return wire, json.loads((folder / "operators.json").read_bytes())


def iso(text):
    return dt.datetime.strptime(text, "%d.%m.%Y").date().isoformat()


def fetch_operators(ships, active, old, today, first_year):
    out = {}
    with requests.Session() as client:
        client.headers["User-Agent"] = "BlaaHagkerfid/1.0 (gagnarannsoknir; vessel statistics)"
        source = _PublicData(client)
        for nr in sorted(ships):
            check(nr.isdigit(), "Invalid vessel number")
            cached = old.get(nr)
            # Stagger company rechecks across weekdays. Unseen vessels are always fetched.
            ttl = 7 if nr in active else 35
            if cached:
                age = (today - Date.fromisoformat(cached[0])).days
                if age == 0 or (0 < age < ttl and (int(nr) - today.toordinal()) % ttl):
                    out[nr] = cached
                    continue
            entries = source.query(HISTORY, {"skipnr": nr}, "vesselSkipasaga")
            check(isinstance(entries, list), "Missing ship history")
            history = []
            for row in entries:
                end = iso(row["validTo"])
                if end >= ARCHIVE_START:
                    history.append([iso(row["validFrom"]), end, company((row.get("operator") or {}).get("name"))])
            check(history or not (cached and any(h[1] >= ARCHIVE_START for h in cached[1])), "Unexpected empty ship history")
            out[nr] = [today.isoformat(), history]
    return out


def attach(wire, operators):
    def find(nr, date):
        return next((name for a, b, name in operators[nr][1] if a <= date <= b), "")
    for item in wire["months"].values():
        for row in item["rows"]:
            row[4] = find(row[2], row[1])
    for item in wire["quotas"].values():
        for row in item["rows"]:
            row[3] = find(row[1], item["asOf"])


def calendar_windows(end):
    day = Date.fromisoformat(ARCHIVE_START)
    while day <= end:
        last = min(end,day.replace(day=calendar.monthrange(day.year,day.month)[1]))
        yield day,last
        day = last + DAY


def refresh(old, saved_ops, today, cache):
    current,past = ranges(today-DAY)
    wire = dict(version=1, year=current[0], date=str(today), through=str(current[1]),
                previousThrough=str(past[1]), months={}, quotas={}, species={}, start=ARCHIVE_START)
    ships,active = set(),set()
    for year,end in (current,past):
        key = str(year)
        last_quota = old.get("quotas",{}).get(key)
        if year==current[0] or not last_quota or last_quota["asOf"]!=str(Date(year+1,8,31)) or today.weekday()==6:
            print("Quota",year,flush=True)
            q = fetch_quota(year,today,cache)
            prev = last_quota and len(last_quota["rows"]) or 0
            check(len(q["quota"])>=prev*.90,"Large drop in number of quota records")
            quota = dict(rows=q["quota"],asOf=q["asOf"],species=q["species"])
        else:
            quota = last_quota
        wire["quotas"][key] = quota
        wire["species"] = {**quota["species"],**wire["species"]}
        ships.update(r[1] for r in quota["rows"])
        if year==current[0]:
            active.update(r[1] for r in quota["rows"])
    for a,b in calendar_windows(current[1]):
        key = str(a)[:7]
        previous = old.get("months",{}).get(key)
        offset = (a.year*12+a.month)%28
        if (not previous or previous["end"]!=str(b) or (current[1]-b).days<14
                or (today.toordinal()-offset)%28==0):
            print("Landings",a,b,flush=True)
            item = fetch_landings(a,b,cache)
            item["end"] = str(b)
            if previous and previous["end"]<=str(b):
                check(len(item["rows"])>=len(previous["rows"])*.93,"Unexpected reduction in landings")
        else:
            item=previous
        wire["months"][key]=item
        ships.update(r[2] for r in item["rows"])
        if a>=Date(current[0],9,1):
            active.update(r[2] for r in item["rows"])
    print("Checking vessel registrations",len(ships),flush=True)
    if old.get("start")!=ARCHIVE_START:
        saved_ops={}
    operators=fetch_operators(ships,active,saved_ops,today,2025)
    attach(wire,operators)
    return wire,operators


def verify(wire):
    if 'start' not in wire:
        return verify_legacy(wire)
    expect=ranges(Date.fromisoformat(wire['date'])-DAY)
    check(wire['start']==ARCHIVE_START and wire['year']==expect[0][0],"Unexpected time span")
    check([wire["through"],wire["previousThrough"]]==[str(d) for _,d in expect],"Invalid comparison dates")
    windows=list(calendar_windows(expect[0][1]))
    check(set(wire['months'])=={str(a)[:7] for a,b in windows},"Missing or unexpected months")
    counted=set()
    summary=[]
    for y,end in expect:
        seen=set()
        q=wire['quotas'][str(y)]
        for r in q['rows']:
            check(len(r)==11 and all(type(v) is int for v in r[4:]) and r[8]-r[9]==r[10],"Invalid quota")
            check((r[0],r[1]) not in seen and r[0] in wire['species'] and company(r[3])==r[3],"Duplicate or invalid quota")
            seen.add((r[0],r[1]))
        check(any(r[0]=='1' for r in q['rows']),"Cod missing")
        summary.append(dict(year=y,n=0,kg=0,quota=len(seen)))
    archive=dict(n=0,kg=0,missing=0,whales=0,total=0)
    for a,b in windows:
        part=wire['months'][str(a)[:7]]
        n=len(part['rows'])
        check(part['end']==str(b) and n==part['matchedLandings'],"Incomplete monthly data")
        check(part['total']==n+part["recordedUnweighedOrMissing"]+part["excludedWhaleCount"],"Unaccounted landing")
        check(n or (b-a).days<4,"Unexpected empty month")
        check(all(type(part[k]) is int and part[k]>=0 for k in ('total','recordedUnweighedOrMissing','excludedWhaleCount')), 'Invalid coverage totals')
        archive['n']+=n
        archive['missing']+=part["recordedUnweighedOrMissing"]
        archive['whales']+=part["excludedWhaleCount"]
        archive['total']+=part['total']
        for r in part['rows']:
            check(len(r)==9 and r[0] not in counted and str(a)<=r[1]<=str(b),"Invalid date or duplicate landing")
            counted.add(r[0])
            check(company(r[4])==r[4],"Only corporate names")
            check(r[-1] and all(name and name!="Langreyður" and type(v) is int and v>0 for name,v in r[-1]),"Invalid weight")
            kg=sum(v for _,v in r[-1])
            archive['kg']+=kg
            for stat, (y,end) in zip(summary,expect):
                if f"{y}-09-01"<=r[1]<=str(end):
                    stat['n']+=1
                    stat['kg']+=kg
    if "archive" in wire:
        check(wire["archive"] == archive and wire["summary"] == summary, "Snapshot totals mismatch")
    wire['archive']=archive
    wire['summary']=summary
    fmt=lambda x:format(archive[x],',').replace(',','.')
    wire['coverage']=(f"Alls eru {fmt('n')} landanir með skráð magn af {fmt('total')} færslum á öllu tímabilinu. "
                      f"Undanskildar eru {fmt('missing')} færslur án magns og {fmt('whales')} færslur um langreyðar.")


def verify_legacy(wire):
    expect = ranges(Date.fromisoformat(wire["date"]) - DAY)
    check([wire["through"], wire["previousThrough"]] == [str(d) for _, d in expect], "Invalid comparison dates")
    check(expect[0][0] == wire["year"], "Invalid fishing year")
    total_ids = set()
    summaries = []
    for y, end in expect:
        quota = wire["quotas"][str(y)]
        qrows = quota["rows"]
        seen = set()
        for r in qrows:
            key = (r[0], r[1])
            check(key not in seen and r[0] in wire["species"], "Duplicate or unknown quota")
            seen.add(key)
            check(len(r)==11 and all(type(v) is int for v in r[4:]) and r[8]-r[9]==r[10], "Quota mismatch")
            check(company(r[3]) == r[3], "Only public corporate names are allowed")
        check(any(r[0]=="1" for r in qrows), "Cod missing")
        stat = dict(year=y, n=0, kg=0, quota=len(qrows), missing=0, whales=0, total=0)
        for a,b in months(y,end):
            item = wire["months"][str(a)[:7]]
            check(item["end"] == str(b), "Coverage gap")
            n = len(item["rows"])
            check(item["matchedLandings"] == n, "Count mismatch")
            check(item["total"] == n + item["recordedUnweighedOrMissing"] + item["excludedWhaleCount"], "Unaccounted landing")
            stat["n"] += n
            stat["missing"] += item["recordedUnweighedOrMissing"]
            stat["whales"] += item["excludedWhaleCount"]
            stat["total"] += item["total"]
            for r in item["rows"]:
                check(len(r)==9 and r[0] not in total_ids and str(a)<=r[1]<=str(b), "Duplicate or out of range landing")
                total_ids.add(r[0])
                check(company(r[4]) == r[4], "Only public corporate names are allowed")
                check(r[-1] and all(sp and sp!="Langreyður" and type(kg) is int and kg>0 for sp,kg in r[-1]), "Invalid landing weight")
                stat["kg"] += sum(line[1] for line in r[-1])
        check(stat["n"] or (end - Date(y,9,1)).days < 4, "Empty fishing year")
        summaries.append(stat)
    wire["summary"] = summaries
    def fmt(n):
        return format(n, ",").replace(",", ".")
    wire["coverage"] = " ".join(
        f"Fiskveiðiárið {s['year']}/{str(s['year']+1)[-2:]} eru {fmt(s['n'])} landanir með skráð magn af {fmt(s['total'])} færslum á tímabilinu. "
        f"Undanskildar eru {fmt(s['missing'])} færslur án magns og {fmt(s['whales'])} færslur um langreyðar."
        for s in summaries)


def ticker(wire):
    """Compact ticker and port map totals in kg. Landings and quota charges differ."""
    labels = {"1": "Þorskur", "2": "Ýsa", "3": "Ufsi",
              "5": "Karfi / Gullkarfi", "6": "Langa", "7": "Blálanga",
              "8": "Keila", "9": "Steinbítur", "13": "Hlýri", "14": "Skötuselur",
              "22": "Grálúða", "23": "Skarkoli",
              "24": "Þykkvalúra / Sólkoli", "25": "Langlúra", "27": "Sandkoli", "95": "Djúpkarfi"}
    ports = {port: dict(kg=0, n=0, ships=set()) for port in (
        "Ísafjörður", "Akureyri", "Þórshöfn", "Vopnafjörður",
        "Neskaupstaður", "Hornafjörður", "Vestmannaeyjar", "Reykjavík")}
    start = f"{wire['year']}-09-01"
    landed = {}
    for month in wire["months"].values():
        if month["end"] < start:
            continue
        for row in month["rows"]:
            if start <= row[1] <= wire["through"]:
                port = ports.get((row[5] or "").strip())
                if port is not None:
                    port["n"] += 1
                    port["ships"].add(row[2])
                    port["kg"] += sum(kg for _, kg in row[8])
                for name, kg in row[8]:
                    landed[name] = landed.get(name, 0) + kg
    quota = wire["quotas"][str(wire["year"])]
    items = {}
    for stock, name in labels.items():
        rows = [row for row in quota["rows"] if row[0] == stock]
        if not rows or name not in landed:
            continue
        items[stock] = dict(landedKg=landed[name],
                            chargedKg=sum(r[9] for r in rows),
                            quotaKg=sum(r[8] for r in rows))
    for port in ports.values():
        port["ships"] = len(port["ships"])
    return dict(asOf=quota["asOf"], stocks=items, ports=ports)


def save(folder, wire, operators, stamp):
    verify(wire)
    totals = ticker(wire)
    wire["checkedAt"] = stamp
    for group in ("months","quotas"):
        for item in wire[group].values():
            rows = item["rows"]
            item["rows"] = pack(rows)
            check(unpack(item["rows"]) == rows, "Encoding error")
    # One compressed block per month keeps Git delta sizes modest.
    raw = json.dumps(wire, ensure_ascii=False, allow_nan=False, indent=1).encode() + b"\n"
    status = {k: wire[k] for k in ("version","checkedAt","date","through","previousThrough","year","summary","start","archive")}
    status["ticker"] = totals
    status["sha256"] = hashlib.sha256(raw).hexdigest()
    folder.mkdir(exist_ok=True, parents=True)
    for name, body in (("operators", serialize(operators)), ("latest", raw), ("status", serialize(status))):
        tmp = folder / (name + ".pending")
        tmp.write_bytes(body)
        tmp.replace(folder / (name + ".json"))
    print(status)


def main(folder):
    today = dt.datetime.now(dt.timezone.utc).date()
    old, saved = load_data(folder)
    if old:
        verify(old)
        check(old["date"] <= str(today), "Previous date in future")
        if os.environ.get("CHECK_ONCE") == "1" and old["date"] == str(today):
            print("Already refreshed today")
            return
    with tempfile.TemporaryDirectory(prefix="fiskistofa-",dir=folder.parent) as cache:
        wire, operators = refresh(old, saved, today, Path(cache))
    stamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00","Z")
    check(stamp.startswith(str(today)), "Restart after midnight")
    save(folder, wire, operators, stamp)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
