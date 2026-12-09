import sys, json, datetime as D
sys.path.insert(0, '.')
import analyze as A, model as M
meta, stations = A.load('data/20261206b')
idx, first, last = A.complete_days(meta, stations)
dem, daily, sess, mirror = A.demand(meta, stations, idx)
out = {}
days = [first + D.timedelta(days=i) for i in range(len(idx))]
out['daily'] = [dict(day=f'{d.month}/{d.day}', n=n, w=int(d.weekday() >= 5)) for d, n in zip(days, dem['byDay'])]
name = {d['station']['no']: d['station']['name'] for d in stations}
def nm(s):
    if s.endswith('監理所'): return s
    return s.replace('監理站', '').replace('監理分站', '分站')
rk = sorted(((sum(v), no) for (no, c), v in daily.items() if c == '3'), reverse=True)
out['rank'] = [dict(s=nm(name[no]), n=n) for n, no in rk]
hrs = {d['station']['no']: [s for s in d['stats'] if s['licenseType']=='3'][0]['byHour'] for d in stations if any(s['licenseType']=='3' for s in d['stats'])}
out['hours'] = [dict(s=nm(name[no]), h=','.join(map(str, hrs[no]))) for n, no in rk[:12]]
# curves
ps, _ = A.pairs(stations, mirror)
surv = A.survival(ps)
f = surv['3']['fits']
ds = [1, 2, 3, 5, 10, 15, 20, 30, 45, 60, 90, 120]
sfL, sfW = f['lognormal']['_sf'], f['weibull']['_sf']
out['curve'] = [dict(d=d, ln=round(M.catch_prob(sfL, d, 5)*100, 1), wb=round(M.catch_prob(sfW, d, 5)*100, 1), dl=round(M.detect_share(sfL, d)*100, 1), dw=round(M.detect_share(sfW, d)*100, 1)) for d in ds]
# marginal gain between consecutive grids, per extra request/hour
mg = []
for a, b in zip(ds[::-1][1:], ds[::-1][:-1]):   # a smaller interval
    pass
pairs_ = [(60,30),(30,15),(15,10),(10,5),(5,2),(2,1)]
for big, small in pairs_:
    extra = 60/small - 60/big
    gl = (M.catch_prob(sfL, small, 5) - M.catch_prob(sfL, big, 5))*100/extra
    gw = (M.catch_prob(sfW, small, 5) - M.catch_prob(sfW, big, 5))*100/extra
    mg.append(dict(step=f'{big}→{small} 分', ln=round(gl, 2), wb=round(gw, 2), extra=round(extra)))
out['marg'] = mg
# per-station recommendation (lognormal_station, floor 15)
a = A.allocation(stations, daily, sess, surv, len(idx), mirror, A.station_fits(ps))
print(a['results']['lognormal_station'][3]['policy'])
# need all intervals: recompute quickly
combos = [(d['station']['no'], d['station']['name'], c) for d in stations for c in A.HOT]
rows = a['results']['lognormal_station'][3]['topIntervals']
cur = a['results']['lognormal_station'][0]
out['alloc'] = [dict(s=r['combo'].replace('監理站', '').replace('普通重型機車', '').replace('監理分站', '分站').strip(), perDay=round(r['trainPerDay'], 1), iv=round(r['interval'], 1)) for r in rows if r['interval'] < 1000 and 'ᴺ' not in r['combo'] and '重型機車' in r['combo']]
json.dump(out, open('results/chartdata.json', 'w', encoding='utf-8'), ensure_ascii=False)
print(json.dumps(out['curve'], ensure_ascii=False)); print(json.dumps(out['marg'], ensure_ascii=False)); print(json.dumps(out['alloc'], ensure_ascii=False))
print(len(out['alloc']))
