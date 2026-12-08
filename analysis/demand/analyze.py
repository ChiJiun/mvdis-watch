"""需求、存活、更新頻率與請求分配分析。

用法：python analyze.py data/20261126
輸入：<資料夾>/meta.json 與 <資料夾>/st/<站號>.json（公開 API /api/meta、/api/station 的原始回應）
輸出：<資料夾>/../../results/<資料夾名>.json，並在終端機印出摘要
"""
import collections as C
import datetime as D
import glob
import json
import os
import sys

import model as M

TW = D.timezone(D.timedelta(hours=8))
HOT = ('3', '5', 'A')
MIN_STATION_FIT_N = 60       # 單一站的配對數達到這個值，才用該站自己的模型
MIN_FIT_N = 20               # 配對數少於這個值的照類不單獨擬合，改用熱門層合併模型
NAMES = {'3': '普通重型機車', '5': '普通輕型機車', 'A': '普通小型車'}
SCAN_MIN = 108 / 11          # 熱門層 108 組、每分鐘 11 次 → 每組約 9.82 分鐘掃一次
HOT_BUDGET = 11.0            # 熱門層每分鐘的請求數；冷門層的 3 次不動
# 分配：完整日的前半（無條件進位）用來決定分配，後半用來驗證
MIN_RATE_SHORT = 1.0         # 分類門檻：每天釋位次數
FULL_SHARE = 0.9             # 分類門檻：未來場次額滿比例


def twdate(ms):
    return D.datetime.fromtimestamp(ms / 1000, TW).date()


def load(folder):
    meta = json.load(open(os.path.join(folder, 'meta.json'), encoding='utf-8'))
    stations = [json.load(open(p, encoding='utf-8'))
                for p in sorted(glob.glob(os.path.join(folder, 'st', '*.json')))]
    missing = {s['no'] for s in meta['stations']} - {d['station']['no'] for d in stations}
    if missing:
        sys.exit(f'缺少站別資料：{sorted(missing)}')
    return meta, stations


def complete_days(meta, stations):
    """byDay 最後一格是快照當天（不完整）。回傳完整日在 byDay 的索引範圍與日期。"""
    todays = {d['today'] for d in stations} | {meta['today']}
    if len(todays) != 1:
        sys.exit(f'各檔案快照日期不同：{todays}')
    today = D.date.fromisoformat(todays.pop())
    first_ms = min(s['first_seen'] for d in stations for s in d['slots'])
    first_day = twdate(first_ms) + D.timedelta(days=1)       # 第一天只蒐集到晚上，排除
    n = (today - first_day).days
    return list(range(29 - n, 29)), first_day, today - D.timedelta(days=1)


MIRROR_PAIRS = (('3', '5'), ('C', 'D'), ('E', 'F'), ('G', 'H'))
BATCH_MIN = 5                # 同站同照類在 90 秒內釋出幾個場次以上算批次


def future_quota(d, lt):
    return {(s['exam_date'], s['sec_key']): s['quota']
            for s in d['slots'] if s['license_type'] == lt and s['exam_date'] > d.get('slotsToday', d['today'])}


def mirrors(stations, daily):
    """找出「照類 b 的名額就是照類 a 的名額」的 (站號, b)。條件：b 的未來場次至少 95% 在 a 也有且名額相同，
    而且完整日的釋位總數相差不超過 15%（次數太少時不看這條）。"""
    out, evidence = set(), C.defaultdict(lambda: [0, 0])
    for d in stations:
        no = d['station']['no']
        for a, b in MIRROR_PAIRS:
            qa, qb = future_quota(d, a), future_quota(d, b)
            if not qb:
                continue
            shared = [k for k in qb if k in qa]
            same = sum(qa[k] == qb[k] for k in shared)
            evidence[a + '+' + b][0] += len(shared)
            evidence[a + '+' + b][1] += same
            na, nb = sum(daily.get((no, a), [0])), sum(daily.get((no, b), [0]))
            close = max(na, nb) < 20 or abs(na - nb) <= 0.15 * max(na, nb)
            if same >= 0.95 * len(qb) and close:
                out.add((no, b))
    return out, {k: dict(shared=v[0], sameQuota=v[1]) for k, v in evidence.items()}


def batches(stations, mirror):
    """同一次掃描裡一口氣放出很多場次的情況（只能用原始事件判斷）。"""
    total, in_batch, ids = 0, 0, set()
    per = C.defaultdict(lambda: dict(releases=0, inBatch=0, batches=0, times=C.Counter()))
    for d in stations:
        no, name = d['station']['no'], d['station']['name']
        for lt in HOT:
            if (no, lt) in mirror:
                continue
            rel = sorted((e for e in d['events'] if e['license_type'] == lt and e['kind'] == 'released'),
                         key=lambda e: e['at'])
            groups = []
            for e in rel:
                if groups and e['at'] - groups[-1][-1]['at'] <= 90_000:
                    groups[-1].append(e)
                else:
                    groups.append([e])
            for g in groups:
                total += len(g)
                per[name]['releases'] += len(g)
                if len(g) >= BATCH_MIN:
                    in_batch += len(g)
                    ids.update(e['id'] for e in g)
                    per[name]['inBatch'] += len(g)
                    per[name]['batches'] += 1
                    per[name]['times'][D.datetime.fromtimestamp(g[0]['at'] / 1000, TW).strftime('%m-%d %H:%M')] += len(g)
    top = [dict(station=k, **{**v, 'times': dict(sorted(v['times'].items()))})
           for k, v in per.items() if v['batches']]
    return dict(releases=total, inBatch=in_batch, stations=sorted(top, key=lambda x: -x['inBatch'])), ids


def demand(meta, stations, idx):
    types = {t['code']: t['name'] for t in meta['licenseTypes']}
    daily = {}                                   # (站號, 照類) -> 完整日每天釋位數
    hours = {}
    for d in stations:
        for s in d['stats']:
            daily[(d['station']['no'], s['licenseType'])] = [s['byDay'][i] for i in idx]
            hours[(d['station']['no'], s['licenseType'])] = s['byHour']
    mirror, mirror_evidence = mirrors(stations, daily)
    raw_total = sum(map(sum, daily.values()))
    raw_by_type = {c: sum(sum(v) for k, v in daily.items() if k[1] == c) for c in types}
    for k in mirror:
        daily.pop(k, None)                       # 同一批名額只算一次
    sess = C.defaultdict(lambda: [0, 0])         # (站號, 照類) -> [未來場次, 額滿場次]
    for d in stations:
        for s in d['slots']:
            if s['exam_date'] > d.get('slotsToday', d['today']) and (d['station']['no'], s['license_type']) not in mirror:
                v = sess[(d['station']['no'], s['license_type'])]
                v[0] += 1
                v[1] += s['quota'] == -1
    total = sum(map(sum, daily.values()))
    kept = [v for k, v in hours.items() if k not in mirror]
    by_hour = [sum(v[h] for v in kept) for h in range(24)]       # 30 天視窗，含快照當天上午
    peaks = []
    for (no, code), v in hours.items():
        if (no, code) not in mirror and sum(v) >= 50:
            h = max(range(24), key=lambda i: v[i])
            peaks.append(dict(station=next(d['station']['name'] for d in stations if d['station']['no'] == no),
                              license=types[code], hour=h, atPeak=v[h], total=sum(v), share=v[h] / sum(v)))
    peaks.sort(key=lambda x: -x['share'])
    by_type = []
    for code, name in types.items():
        rel = sum(sum(v) for k, v in daily.items() if k[1] == code)
        n = sum(v[0] for k, v in sess.items() if k[1] == code)
        full = sum(v[1] for k, v in sess.items() if k[1] == code)
        by_type.append(dict(code=code, name=name, released=rel, share=rel / total,
                            sessions=n, full=full, fullShare=full / n if n else None))
    by_type.sort(key=lambda x: -x['released'])
    ranked = sorted((sum(v) for v in daily.values()), reverse=True)
    name_of = {d['station']['no']: d['station']['name'] for d in stations}
    top = sorted(daily.items(), key=lambda kv: -sum(kv[1]))[:15]
    top = [dict(station=name_of[k[0]], license=types[k[1]], released=sum(v), perDay=sum(v) / len(idx),
                sessions=sess.get(k, [0, 0])[0], full=sess.get(k, [0, 0])[1]) for k, v in top]
    # 熱門層 108 組分四類
    classes = C.Counter()
    members = C.defaultdict(list)
    rel_in = C.Counter()
    for d in stations:
        for code in HOT:
            k = (d['station']['no'], code)
            if k in mirror:
                classes['mirror'] += 1
                continue
            n, full = sess.get(k, [0, 0])
            rate = sum(daily.get(k, [0])) / len(idx)
            if n == 0:
                c = 'none'
            elif full / n < FULL_SHARE:
                c = 'open'
            elif rate >= MIN_RATE_SHORT:
                c = 'short_active'
            else:
                c = 'short_quiet'
            classes[c] += 1
            rel_in[c] += sum(daily.get(k, [0]))
            members[c].append(f"{d['station']['name']} {NAMES[code]}")
    today = D.date.fromisoformat(meta['today'])
    weekday = [(today - D.timedelta(days=29 - i)).weekday() for i in idx]
    return dict(rawTotal=raw_total, rawByType=raw_by_type, mirrorEvidence=mirror_evidence,
                mirrorCombos=sorted(f'{name_of[a]} {b}' for a, b in mirror),
                peaks=peaks, weekday=weekday, total=total, days=len(idx), byType=by_type, byHour=by_hour,
                byDay=[sum(v[i] for v in daily.values()) for i in range(len(idx))],
                combosWithRelease=sum(1 for v in ranked if v),
                top10Share=sum(ranked[:10]) / total, top20Share=sum(ranked[:20]) / total,
                top=top, classes=dict(classes), classReleases=dict(rel_in), classMembers=members), daily, sess, mirror


def pairs(stations, mirror):
    """把原始事件配成「釋位 → 又額滿」。每站 API 只回最近 200 筆事件，
    但截掉的是舊事件，所以視窗內的每次釋位都能往後追到底。"""
    out, slot_rel = [], C.Counter()
    for d in stations:
        open_ = {}
        for e in sorted(d['events'], key=lambda e: (e['at'], e['id'])):
            lt = e['license_type']
            if lt not in HOT or (d['station']['no'], lt) in mirror:
                continue
            key = (lt, e['exam_date'], e['sec_key'])
            if e['kind'] == 'released':
                open_[key] = e
                slot_rel[(d['station']['no'],) + key] += 1
            elif e['kind'] in ('filled', 'gone') and key in open_:
                rel = open_.pop(key)
                gap = (e['at'] - rel['at']) / 60000
                k = max(1, round(gap / SCAN_MIN))
                filled = e['kind'] == 'filled'
                out.append(make_pair(d, rel, gap, k if filled else k - 1, filled, e['at']))
        for rel in open_.values():
            gap = (d['at'] - rel['at']) / 60000
            out.append(make_pair(d, rel, gap, int(gap // SCAN_MIN), False, None))
    return out, slot_rel


def make_pair(d, rel, gap, k, filled, end_ms):
    exam = D.date.fromisoformat(rel['exam_date'])
    return dict(id=rel['id'], station=d['station']['name'], lt=rel['license_type'], gap=gap, k=k, filled=filled,
                quota=rel['new_quota'], leadRelease=(exam - twdate(rel['at'])).days,
                leadEnd=(exam - twdate(end_ms)).days if end_ms else None)


def obs_of(ps):
    return [(p['k'], p['filled']) for p in ps]


CHECK_J = (1, 2, 3, 6, 18)


def survival(ps):
    out = {}
    for code in HOT + ('ALL',):
        sub = [p for p in ps if code in ('ALL', p['lt'])]
        if len(sub) < MIN_FIT_N:
            continue
        obs = obs_of(sub)
        km = M.kaplan_meier(obs)
        fits = {}
        for fam in M.FAMILIES:
            f = M.fit(fam, obs, SCAN_MIN)
            fits[fam] = dict(params=f.params, loglik=f.loglik, aic=f.aic,
                             curve=M.model_survival(f.sf, SCAN_MIN, CHECK_J),
                             detectShare=M.detect_share(f.sf, SCAN_MIN), _sf=f.sf)
        out[code] = dict(n=len(sub), censored=sum(not p['filled'] for p in sub),
                         km={j: km.get(j, min(km.values())) for j in CHECK_J}, fits=fits,
                         best=min(fits, key=lambda k: fits[k]['aic']))
    return out


def station_fits(ps):
    """配對數足夠的（站, 照類）各自擬合對數常態。回傳 {(站名, 照類): Fit}。"""
    groups = C.defaultdict(list)
    for p in ps:
        groups[(p['station'], p['lt'])].append(p)
    return {k: M.fit('lognormal', obs_of(v), SCAN_MIN) for k, v in groups.items() if len(v) >= MIN_STATION_FIT_N}


def station_survival(ps, min_n=30):
    out = []
    groups = C.defaultdict(list)
    for p in ps:
        groups[(p['station'], p['lt'])].append(p)
    for (st, lt), sub in groups.items():
        if len(sub) >= min_n:
            km = M.kaplan_meier(obs_of(sub))
            get = lambda j: km.get(j, min(km.values()))
            out.append(dict(station=st, license=NAMES[lt], n=len(sub), open10=get(1), open60=get(6), open180=get(18)))
    return sorted(out, key=lambda x: x['open60'])


def catch_table(surv, ds=(1, 2, 5, 10, 30, 60, 120), rs=(2, 5, 15, 60)):
    out = {}
    for code in (c for c in HOT if c in surv):
        rows = []
        for r in rs:
            for d in ds:
                v = {fam: M.catch_prob(f['_sf'], d, r) for fam, f in surv[code]['fits'].items()}
                rows.append(dict(d=d, r=r, best=v[surv[code]['best']], lo=min(v.values()), hi=max(v.values()), **v))
        out[code] = rows
    return out


def allocation(stations, daily, sess, surv, idx_len, mirror, st_fits, r=5.0):
    """熱門層 11 次/分的分配。前 TRAIN_DAYS 天決定分配，後面的日子驗證。"""
    combos = [(d['station']['no'], d['station']['name'], c) for d in stations for c in HOT]
    train_days = (idx_len + 1) // 2
    train = [sum(daily.get((no, c), [0] * idx_len)[:train_days]) / train_days for no, _, c in combos]
    test = [sum(daily.get((no, c), [0] * idx_len)[train_days:]) / (idx_len - train_days) for no, _, c in combos]
    # 有沒有場次：用快照判斷（快照在驗證期之後，這點會略為高估「略過空組合」的效果）
    active = [sess.get((no, c), [0, 0])[0] > 0 or train[i] > 0 for i, (no, _, c) in enumerate(combos)]
    results = {}
    for fam in list(M.FAMILIES) + ['lognormal_station']:
        base = 'lognormal' if fam == 'lognormal_station' else fam
        sfs, share = [], []
        for _, name, c in combos:
            pooled = surv.get(c, surv['ALL'])['fits'][base]
            fit = st_fits.get((name, c)) if fam == 'lognormal_station' else None
            sfs.append(fit.sf if fit else pooled['_sf'])
            share.append(M.detect_share(fit.sf, SCAN_MIN) if fit else pooled['detectShare'])
        w_train = [x / s for x, s in zip(train, share)]      # 換算成真正的釋出率（含看不到的）
        w_test = [x / s for x, s in zip(test, share)]

        def score(intervals):
            return sum(w * M.catch_prob(sf, d, r) for w, sf, d in zip(w_test, sfs, intervals) if w) / sum(w_test)

        rows = []
        uniform = [SCAN_MIN] * len(combos)
        rows.append(dict(policy='現行：108 組平均分配', share=score(uniform), intervals=uniform))
        # 鏡像組合的資料可由來源組合提供：合併後不必另外查詢；只略過空組合時它們仍佔名額
        merged = [a and (no, c) not in mirror for a, (no, _, c) in zip(active, combos)]
        with_mirror = [a or (no, c) in mirror for a, (no, _, c) in zip(active, combos)]
        n_act = sum(with_mirror)
        skip = [n_act / HOT_BUDGET if a else 24 * 60 for a in with_mirror]
        # 空組合每天仍複查一次，其請求量約 (108-n)/1440 次/分，可忽略
        rows.append(dict(policy='略過無場次組合後平均分配', share=score(skip), intervals=skip))
        mskip = [sum(merged) / HOT_BUDGET if a else 24 * 60 for a in merged]
        rows.append(dict(policy='再合併共用名額的查詢', share=score(mskip), intervals=mskip))
        for floor in (15, 30, 60):
            ia = [i for i, a in enumerate(merged) if a]
            f = M.allocate([w_train[i] for i in ia], [sfs[i] for i in ia],
                           HOT_BUDGET - (len(combos) - len(ia)) / 1440, r, 1 / floor, 1.0)
            iv = [24 * 60] * len(combos)
            for i, x in zip(ia, f):
                iv[i] = 1 / x
            rows.append(dict(policy=f'再依釋位率分配（每組最慢 {floor} 分鐘）', share=score(iv), intervals=iv))
        base_iv = rows[0]['intervals']
        for row in rows:
            iv = row.pop('intervals')
            act = [x for x, a in zip(iv, merged) if a]
            row['faster'] = sum(x < b - 0.05 for x, b, a in zip(iv, base_iv, merged) if a)
            row['slower'] = sum(x > b + 0.05 for x, b, a in zip(iv, base_iv, merged) if a)
            row['maxInterval'] = max(act)
            row['minInterval'] = min(act)
            top = sorted(range(len(combos)), key=lambda i: -train[i])[:30]
            row['topIntervals'] = [dict(combo=f'{combos[i][1]} {NAMES[combos[i][2]]}', trainPerDay=train[i],
                                        testPerDay=test[i], interval=iv[i]) for i in top]
        results[fam] = rows
    return dict(r=r, stationModels=len(st_fits), mergedCombos=sum(merged),
                activeCombos=sum(a or (no, c) in mirror for a, (no, _, c) in zip(active, combos)), trainDays=train_days, testDays=idx_len - train_days, results=results)


def checks(ps, slot_rel, surv):
    """會讓「又額滿 = 被人搶走」這個解讀失真的幾件事。"""
    filled = [p for p in ps if p['filled']]
    lead = lambda key, xs: dict(sorted(C.Counter(min(p[key], 8) for p in xs).items()))
    early = [p for p in ps if p['leadRelease'] > 7]
    long_cut = [(min(p['k'], 36), p['filled'] and p['k'] <= 36) for p in ps if p['lt'] == '3']
    km_early = M.kaplan_meier(obs_of([p for p in early if p['lt'] == '3']))
    fit_cut = M.fit(surv['3']['best'], long_cut, SCAN_MIN)
    return dict(
        pairs=len(ps), filled=len(filled),
        leadDaysAtRelease=lead('leadRelease', ps), leadDaysAtFilled=lead('leadEnd', filled),
        quotaAtRelease=dict(C.Counter(min(p['quota'], 3) for p in ps)),
        slotsReleasedOnce=sum(v == 1 for v in slot_rel.values()),
        slotsReleasedRepeatedly=sum(v > 1 for v in slot_rel.values()),
        releasesFromRepeatedSlots=sum(v for v in slot_rel.values() if v > 1),
        sens_lead_over_7days=dict(n=len([p for p in early if p['lt'] == '3']),
                                  open10=km_early.get(1), open60=km_early.get(6)),
        sens_censor_6h=dict(params=fit_cut.params,
                            catch_d10_r5=M.catch_prob(fit_cut.sf, 10, 5),
                            baseline=M.catch_prob(surv['3']['fits'][surv['3']['best']]['_sf'], 10, 5)),
    )


def strip(o):
    if isinstance(o, dict):
        return {k: strip(v) for k, v in o.items() if not str(k).startswith('_')}
    if isinstance(o, list):
        return [strip(v) for v in o]
    return o


def main(folder):
    meta, stations = load(folder)
    idx, first, last = complete_days(meta, stations)
    dem, daily, sess, mirror = demand(meta, stations, idx)
    ps, slot_rel = pairs(stations, mirror)
    surv = survival(ps)
    bat, batch_ids = batches(stations, mirror)
    split = {}
    for label, want in (('batch', True), ('single', False)):
        sub_ps = [p for p in ps if (p['id'] in batch_ids) == want and p['lt'] == '3']
        km = M.kaplan_meier(obs_of(sub_ps))
        split[label] = dict(n=len(sub_ps), km={j: km.get(j, min(km.values())) for j in CHECK_J})
    bat['survivalType3'] = split
    out = dict(
        window=dict(firstCompleteDay=str(first), lastCompleteDay=str(last), days=len(idx), stations=len(stations)),
        demand=dem, survival=surv, stationSurvival=station_survival(ps), catch=catch_table(surv),
        batches=bat, allocation=allocation(stations, daily, sess, surv, len(idx), mirror, station_fits(ps)), checks=checks(ps, slot_rel, surv))
    out = strip(out)
    os.makedirs('results', exist_ok=True)
    path = os.path.join('results', os.path.basename(os.path.normpath(folder)) + '.json')
    json.dump(out, open(path, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    report(out)
    print('\n已寫入', path)


def report(o):
    j = lambda x: json.dumps(x, ensure_ascii=False)
    print('期間', j(o['window']))
    dem = o['demand']
    print('\n== 需求 ==')
    print({k: dem[k] for k in ('total', 'days', 'combosWithRelease', 'top10Share', 'top20Share', 'byDay')})
    for t in dem['byType']:
        print(j(t))
    for t in dem['top']:
        print(j(t))
    print('分類', dem['classes'], '各類釋位數', dem['classReleases'])
    for c in ('short_active', 'short_quiet'):
        print(c, dem['classMembers'].get(c))
    print('byHour', dem['byHour'])
    for p in dem['peaks'][:8]:
        print(j(p))
    print('raw', dem['rawTotal'], dem['rawByType'])
    print('mirror', dem['mirrorEvidence'], len(dem['mirrorCombos']), dem['mirrorCombos'])
    print('weekday', dem['weekday'])
    print('\n== 批次 ==')
    b = o['batches']
    print(b['releases'], b['inBatch'], j(b['survivalType3']))
    for st in b['stations'][:8]:
        print(j(st))
    print('\n== 存活 ==')
    for code, s in o['survival'].items():
        print(code, 'n', s['n'], 'censored', s['censored'], 'best', s['best'])
        print('  KM ', {k: round(v, 3) for k, v in s['km'].items()})
        for fam, f in s['fits'].items():
            print(f'  {fam:11s} aic {f["aic"]:.0f} params {[round(p, 3) for p in f["params"]]} '
                  f'curve {[round(v, 3) for v in f["curve"]]} detect {f["detectShare"]:.3f}')
    for s in o['stationSurvival']:
        print(j(s))
    print('\n== 趕上機率 ==')
    for code, rows in o['catch'].items():
        for r in rows:
            print(code, f"r={r['r']:>2} d={r['d']:>3} best {r['best']:.3f} [{r['lo']:.3f}, {r['hi']:.3f}]")
    a = o['allocation']
    print('\n== 分配 ==', {k: a[k] for k in ('r', 'stationModels', 'activeCombos', 'mergedCombos', 'trainDays', 'testDays')})
    for fam, rows in a['results'].items():
        for row in rows:
            print(fam, row['policy'], f"{row['share']:.3f} faster {row['faster']} slower {row['slower']} "
                  f"min {row['minInterval']:.1f} max {row['maxInterval']:.1f}")
    for t in a['results'][o['survival']['ALL']['best']][4]['topIntervals']:
        print(j(t))
    print('\n== 檢查 ==')
    print(j(o['checks']))


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    main(sys.argv[1] if len(sys.argv) > 1 else 'data/20261126')
