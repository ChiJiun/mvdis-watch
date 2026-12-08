"""把 slot_event 資料表匯出（CSV）轉成 analyze.py 讀得懂的快照格式。

用法：
  python convert_csv.py data/20261206/slot_event.csv data/20261126 data/20261206 "2026-12-06 21:55"

引數：事件 CSV、提供站別與場次資料的舊快照資料夾、輸出資料夾、匯出時間（台灣時間）。

CSV 有完整的事件，所以釋位次數與存活時間都用它重算；CSV 沒有「目前場次表」，
所以額滿比例與共用名額的判斷仍沿用舊快照的 slots（輸出時標成 slotsToday，並在報告中說明）。
"""
import collections as C
import csv
import datetime as D
import json
import os
import sys

TW = D.timezone(D.timedelta(hours=8))


def main(csv_path, old_dir, out_dir, exported):
    export_dt = D.datetime.strptime(exported, '%Y-%m-%d %H:%M').replace(tzinfo=TW)
    export_ms = int(export_dt.timestamp() * 1000)
    today = export_dt.date()
    meta = json.load(open(os.path.join(old_dir, 'meta.json'), encoding='utf-8'))
    old = {}
    for name in os.listdir(os.path.join(old_dir, 'st')):
        d = json.load(open(os.path.join(old_dir, 'st', name), encoding='utf-8'))
        old[d['station']['no']] = d

    events = C.defaultdict(list)
    seen = set()
    for r in csv.DictReader(open(csv_path, encoding='utf-8')):
        if r['run_id']:
            continue                                   # 實驗（replay）事件不算
        if r['id'] in seen:
            sys.exit(f"重複的事件 id：{r['id']}")
        seen.add(r['id'])
        events[r['dmv_no']].append(dict(
            id=int(r['id']), license_type=r['license_type'], dmv_no=r['dmv_no'], exam_date=r['exam_date'],
            sec_key=r['sec_key'], kind=r['kind'],
            old_quota=int(r['old_quota']) if r['old_quota'] != '' else None,
            new_quota=int(r['new_quota']) if r['new_quota'] != '' else None, at=int(r['at'])))
    unknown = set(events) - set(old)
    if unknown:
        sys.exit(f'CSV 有舊快照沒有的站別：{sorted(unknown)}')

    meta['today'] = str(today)
    os.makedirs(os.path.join(out_dir, 'st'), exist_ok=True)
    json.dump(meta, open(os.path.join(out_dir, 'meta.json'), 'w', encoding='utf-8'), ensure_ascii=False)
    for no, d in old.items():
        evs = sorted(events.get(no, []), key=lambda e: (e['at'], e['id']))
        stats = {}
        for e in evs:
            s = stats.setdefault(e['license_type'], dict(
                licenseType=e['license_type'], released=0, filled=0, newSlots=0, lastReleasedAt=None,
                byHour=[0] * 24, byDay=[0] * 30))
            if e['kind'] == 'released':
                t = D.datetime.fromtimestamp(e['at'] / 1000, TW)
                s['released'] += 1
                s['lastReleasedAt'] = e['at']
                s['byHour'][t.hour] += 1
                back = (today - t.date()).days
                if 0 <= back < 30:
                    s['byDay'][29 - back] += 1
            elif e['kind'] == 'filled':
                s['filled'] += 1
            elif e['kind'] == 'new':
                s['newSlots'] += 1
        out = dict(station=d['station'], office=d['office'], licenseTypes=d['licenseTypes'],
                   today=str(today), slotsToday=d['today'], slots=d['slots'],
                   stats=list(stats.values()), events=evs, at=export_ms)
        json.dump(out, open(os.path.join(out_dir, 'st', f'{no}.json'), 'w', encoding='utf-8'), ensure_ascii=False)
    print(f'{sum(map(len, events.values()))} 筆事件，{len(old)} 站，匯出時間 {exported}')


if __name__ == '__main__':
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    main(*sys.argv[1:])
