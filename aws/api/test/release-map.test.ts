/**
 * 釋位地圖的純函式測試（src/stats.ts 的 Kaplan–Meier、src/release-map.ts、src/station-coords.ts），不需要資料庫。
 * /api/release-map 端點和原型逐欄比對的部分在 api.test.ts。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { STATIONS } from '../../../src/catalogue.ts';
import type { EventRow } from '../../../src/db.ts';
import { STATION_COORDS } from '../../../src/station-coords.ts';
import { kaplanMeier, SCAN_MINUTES, survivalAt, survivalObs } from '../../../src/stats.ts';
import { MIN_SAMPLES, releaseMap } from '../../../src/release-map.ts';

const MIN = 60_000;
const T0 = Date.UTC(2026, 11, 1, 0, 0); // 台灣時間 08:00
let nextId = 1;
const ev = (kind: EventRow['kind'], at: number, o: Partial<EventRow> = {}): EventRow => ({
  id: nextId++,
  license_type: '3',
  dmv_no: '41',
  exam_date: '2026-12-20',
  sec_key: '1:1',
  kind,
  old_quota: null,
  new_quota: null,
  at,
  ...o,
});

test('kaplanMeier：和 analysis/demand/model.py 的離散 KM 相同', () => {
  // j=1：4 人在險、1 人額滿 → 0.75；j=2：3 人在險（含 k=2 設限）、0 人 → 0.75；j=3：2 人在險、2 人 → 0
  assert.deepEqual(
    kaplanMeier([
      { k: 1, filled: true },
      { k: 2, filled: false },
      { k: 3, filled: true },
      { k: 3, filled: true },
    ]),
    [1, 0.75, 0.75, 0],
  );
  assert.deepEqual(kaplanMeier([]), [1], '沒有樣本只剩 s[0]');
  assert.deepEqual(kaplanMeier([{ k: 0, filled: false }]), [1], '剛釋出就結束的設限樣本不影響曲線');
  // 全部設限：曲線一直是 1
  assert.deepEqual(kaplanMeier([{ k: 2, filled: false }, { k: 1, filled: false }]), [1, 1, 1]);
});

test('survivalObs：released 配下一個同場次的 filled／gone，間隔換算成掃描次數', () => {
  const scan = 10;
  const obs = survivalObs(
    [
      // 場次 A：22 分鐘後額滿 → round(2.2) = 2 次掃描，事件
      ev('released', T0, { sec_key: 'A' }),
      ev('filled', T0 + 22 * MIN, { sec_key: 'A' }),
      // 場次 B：4 分鐘就額滿 → 至少算 1 次
      ev('released', T0, { sec_key: 'B' }),
      ev('filled', T0 + 4 * MIN, { sec_key: 'B' }),
      // 場次 C：41 分鐘後場次消失 → round(4.1) - 1 = 3，設限
      ev('released', T0, { sec_key: 'C' }),
      ev('gone', T0 + 41 * MIN, { sec_key: 'C' }),
      // 場次 D：decreased 不算被搶光，到 now 都還開著 → floor(59 / 10) = 5，設限
      ev('released', T0, { sec_key: 'D' }),
      ev('decreased', T0 + 5 * MIN, { sec_key: 'D' }),
      // 視窗開頭就額滿、沒看到釋位的：丟掉
      ev('filled', T0 + 1 * MIN, { sec_key: 'E' }),
      // 同場次號但別站：各自配對
      ev('released', T0, { sec_key: 'A', dmv_no: '46' }),
      ev('filled', T0 + 10 * MIN, { sec_key: 'A', dmv_no: '46' }),
    ].reverse(), // 資料庫給的是 at DESC，順序不該影響結果
    T0 + 59 * MIN,
    scan,
  );
  const sorted = (xs: typeof obs) => [...xs].sort((a, b) => a.k - b.k || Number(a.filled) - Number(b.filled));
  assert.deepEqual(
    sorted(obs),
    sorted([
      { k: 2, filled: true },
      { k: 1, filled: true },
      { k: 3, filled: false },
      { k: 5, filled: false },
      { k: 1, filled: true },
    ]),
  );
});

test('survivalObs：同場次釋位 → 額滿 → 再釋位，算兩次', () => {
  const obs = survivalObs(
    [ev('released', T0), ev('filled', T0 + 10 * MIN), ev('released', T0 + 60 * MIN), ev('filled', T0 + 90 * MIN)],
    T0 + 100 * MIN,
    10,
  );
  assert.deepEqual(obs, [
    { k: 1, filled: true },
    { k: 3, filled: true },
  ]);
});

test('survivalAt：10 分鐘、1 小時換算成第幾次掃描；掃描太慢量不到就回 null', () => {
  const km = [1, 0.5, 0.4, 0.3, 0.2, 0.1, 0.05];
  assert.equal(survivalAt(km, 10, 10, SCAN_MINUTES.hot), 0.5, '熱門約 9.8 分鐘一次，10 分鐘 = 第 1 次');
  assert.equal(survivalAt(km, 10, 60, SCAN_MINUTES.hot), 0.05, '60 分鐘 = 第 6 次');
  assert.equal(survivalAt(km, 10, 60, 10), 0.05, '剛好整除也算到第 6 次');
  assert.equal(survivalAt([1, 0.5], 10, 60, SCAN_MINUTES.hot), 0.5, '超出曲線尾端沿用最後一格');
  assert.equal(survivalAt(km, 10, 10, SCAN_MINUTES.cold), null, '冷門 84 分鐘一次，量不到 10 分鐘');
  assert.equal(survivalAt(km, 10, 60, SCAN_MINUTES.cold), null);
  assert.equal(survivalAt([1], 0, 60, SCAN_MINUTES.hot), null, '沒樣本');
});

test('STATION_COORDS：36 站都有，而且落在台澎金馬範圍內', () => {
  assert.equal(STATIONS.length, 36);
  for (const s of STATIONS) {
    const c = STATION_COORDS[s.no];
    assert.ok(c, `${s.name} 沒有座標`);
    assert.ok(c.lat > 21.8 && c.lat < 26.4 && c.lng > 118.1 && c.lng < 122.1, `${s.name} 座標超出範圍`);
  }
  assert.deepEqual(Object.keys(STATION_COORDS).sort(), STATIONS.map((s) => s.no).sort(), '沒有多餘的站');
  // 離島站真的在離島：金門在西、連江在北、澎湖在台灣海峽
  assert.ok(STATION_COORDS['26'].lng < 118.6);
  assert.ok(STATION_COORDS['28'].lat > 26);
  assert.ok(STATION_COORDS['84'].lng < 119.8);
});

test('releaseMap：每站一列，算出次數、每天平均、尖峰小時、撐多久、平常有空位、資料少', () => {
  const now = T0 + 3 * 24 * 60 * MIN;
  const events: EventRow[] = [];
  // 板橋：40 次釋位，全部在台灣時間 08 時，其中 30 次 1 次掃描內額滿、10 次到現在都還開著
  for (let i = 0; i < 40; i++) {
    const at = T0 + (i % 3) * 24 * 60 * MIN + i * MIN;
    events.push(ev('released', at, { sec_key: `s${i}` }));
    if (i < 30) events.push(ev('filled', at + 9 * MIN, { sec_key: `s${i}` }));
  }
  // 蘆洲：只有 2 次，資料少
  events.push(ev('released', T0 + 7 * 60 * MIN, { dmv_no: '46' }));
  events.push(ev('filled', T0 + 7 * 60 * MIN + 20 * MIN, { dmv_no: '46' }));
  events.push(ev('released', T0 + 8 * 60 * MIN, { dmv_no: '46', sec_key: 'x' }));
  // 別的照類不該算進來
  events.push(ev('released', T0, { license_type: 'A' }));

  const m = releaseMap(
    events,
    [
      { dmv_no: '41', total: 20, full: 18 },
      { dmv_no: '54', total: 10, full: 4 },
    ],
    '3',
    now,
  );
  assert.equal(m.stations.length, 36);
  assert.equal(m.days, 30);
  assert.equal(m.minSamples, MIN_SAMPLES);
  assert.equal(m.scanMinutes, 9.82);

  const bq = m.stations.find((s) => s.dmvNo === '41')!;
  assert.equal(bq.released, 40);
  assert.equal(bq.perDay, 1.33);
  assert.equal(bq.peakHour, 8);
  assert.equal(bq.peakHourShare, 1);
  assert.equal(bq.samples, 40);
  assert.equal(bq.lowData, false);
  assert.equal(bq.openAfter10m, 0.25, '30 次在第 1 次掃描就額滿 → 10/40');
  assert.equal(bq.openAfter1h, 0.25, '剩下 10 次一直開著');
  assert.equal(bq.medianFillMinutes, 9);
  assert.equal(bq.futureSlots, 20);
  assert.equal(bq.fullSlots, 18);
  assert.equal(bq.usuallyOpen, false);
  assert.equal(bq.byHour.length, 24);

  const lz = m.stations.find((s) => s.dmvNo === '46')!;
  assert.equal(lz.released, 2);
  assert.equal(lz.samples, 2);
  assert.equal(lz.lowData, true);
  assert.equal(lz.peakHour, 15, '07:00 UTC = 台灣 15 時，兩次各一，取先出現的小時');

  const ml = m.stations.find((s) => s.dmvNo === '54')!;
  assert.equal(ml.usuallyOpen, true, '10 場有 6 場有位');
  assert.equal(ml.released, 0);
  assert.equal(ml.peakHour, null);
  assert.equal(ml.openAfter1h, null, '沒樣本不給比例');

  const none = m.stations.find((s) => s.dmvNo === '84')!;
  assert.equal(none.futureSlots, 0);
  assert.equal(none.usuallyOpen, false, '沒有場次不算平常有空位');
});

test('releaseMap：冷門照類掃描間隔太長，不給 10 分鐘與 1 小時的比例', () => {
  const m = releaseMap(
    [ev('released', T0, { license_type: 'C' }), ev('filled', T0 + 200 * MIN, { license_type: 'C' })],
    [],
    'C',
    T0 + 300 * MIN,
  );
  const s = m.stations.find((x) => x.dmvNo === '41')!;
  assert.equal(m.scanMinutes, 84);
  assert.equal(s.samples, 1);
  assert.equal(s.openAfter10m, null);
  assert.equal(s.openAfter1h, null);
});
