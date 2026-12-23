"""Replay daily rollovers against the source interfaces without an additional harvest."""
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
import copy
import json
import tempfile
import update as u


def land(a,b,_):
    d = a
    rows=[]
    while d <= b:
        rows.append([d.strftime('%Y%m%d'),d.isoformat(),'2763','Test ship','','Port','Gear','Class',[['Species',123]]])
        d += timedelta(days=1)
    return dict(rows=rows,total=len(rows),matchedLandings=len(rows),recordedUnweighedOrMissing=0,excludedWhaleCount=0)


def quota(year,asof,_):
    return dict(species={'1':'Cod'},asOf=str(min(asof,date(year+1,8,31))),quota=[['1','2763','Test ship','',100,0,0,0,100,30,70]])


def ships(ids,active,saved,today,first_year):
    return {i:[str(today),[['2025-01-01','9999-12-31','Test ehf.']]] for i in ids}


def test():
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as td:
        root=Path(td)
        old,saved={},{}
        with patch.object(u,'fetch_landings',land), patch.object(u,'fetch_quota',quota), patch.object(u,'fetch_operators',ships):
            for d in ('2026-12-31','2027-01-01','2027-01-02','2027-08-31','2027-09-01','2027-09-02','2027-09-03','2028-02-29','2028-03-01','2028-03-02','2028-09-02'):
                today=date.fromisoformat(d)
                current,ops=u.refresh(old,saved,today,root)
                u.verify(current)
                assert current['through']==str(today-timedelta(days=1))
                assert current["archive"]["n"] == (today-date(2025,1,1)).days
                assert current["archive"]["kg"] == current["archive"]["n"]*123
                assert "2025-01" in current["months"] and "2025-12" in current["months"]
                assert len(current["months"]["2025-12"]["rows"]) == 31
                if d=='2028-03-01':
                    assert current['previousThrough']=='2027-02-28'
                for y,end in u.ranges(today-timedelta(days=1)):
                    stat=next(row for row in current['summary'] if row['year']==y)
                    assert stat['n']==(end-date(y,9,1)).days+1
                    assert stat['kg']==123*stat['n']
                u.save(root,current,ops,d+'T07:27:25Z')
                old,saved=u.load_data(root)
                u.verify(old)
            for fail in ('gap','kg','duplicates'):
                bad=copy.deepcopy(old)
                if fail=='gap':
                    del bad['months']['2025-04']
                elif fail=='kg':
                    bad['months']['2025-01']['rows'][0][-1][0][1]+=12
                else:
                    bad['months']['2025-03']['rows'][0][0]=bad['months']['2025-02']['rows'][0][0]
                try:
                    u.verify(bad)
                    raise AssertionError(f'accepted {fail}')
                except ValueError:
                    pass
            original=(root/'latest.json').read_bytes()
            bad=copy.deepcopy(old)
            bad['quotas']['2028']['rows'][0][-1]=71
            try:
                u.save(root,bad,saved,'2028-09-02T07:28:11Z')
                raise AssertionError('accepted invalid balance')
            except ValueError:
                assert (root/'latest.json').read_bytes()==original
            print('PASS: full workflow, 11 dates, calendar and season rollovers, leap day and publishing guard')


if __name__=='__main__':
    test()
