/**
 * 釋位地圖（/api/release-map）的彙總。純計算，不碰 IO；Worker 原型與 AWS 版 api 共用。
 *
 * 輸入：某一照類、全部監理站最近 30 天的 released／filled／gone 事件，以及每站今天起的場次數與額滿數。
 * 輸出：每站一列，回答考生三件事——
 *   - 這站多常釋位（30 天釋位次數、每天平均、最集中的小時）
 *   - 釋出的名額通常撐多久（釋位後 10 分鐘、1 小時仍有位的比例，Kaplan–Meier 計數，不套分布模型）
 *   - 這站是不是平常就有空位、不用搶（今天起的場次有一半以上還有名額）
 *
 * 刻意不算「搶到機率」：我們不知道同時有多少人在搶，見 analysis/demand/README.md 的限制一節。
 */
import type { EventRow } from './db.ts';
import { STATIONS, LICENSE_BY_CODE } from './catalogue.ts';
import { STATION_COORDS } from './station-coords.ts';
import { kaplanMeier, releaseStats, SCAN_MINUTES, survivalAt, survivalObs } from './stats.ts';

/** 每站今天起的場次數與其中額滿的數量 */
export type SlotCount = { dmv_no: string; total: number; full: number };

/** 「名額撐多久」的樣本（配對到的釋位次數）少於這個數就標「資料少」 */
export const MIN_SAMPLES = 30;
/** 今天起的場次有這個比例以上還有名額，就算「平常就有空位」 */
export const USUALLY_OPEN_SHARE = 0.5;

export type MapStation = {
  dmvNo: string;
  name: string;
  county: string;
  lat: number;
  lng: number;
  /** 30 天內的釋位次數 */
  released: number;
  /** released ÷ 統計天數 */
  perDay: number;
  lastReleasedAt: number | null;
  /** 台灣時間 0–23 時的釋位次數 */
  byHour: number[];
  /** 釋位最多的小時；沒有釋位時 null */
  peakHour: number | null;
  /** 最多的那個小時占全部釋位的比例 */
  peakHourShare: number | null;
  /** 釋位後被搶光的中位分鐘數（只看有配到 filled 的） */
  medianFillMinutes: number | null;
  /** 釋位後 10 分鐘仍有位的比例；掃描間隔比 10 分鐘長（冷門照類）或沒樣本時 null */
  openAfter10m: number | null;
  /** 釋位後 1 小時仍有位的比例；同上 */
  openAfter1h: number | null;
  /** Kaplan–Meier 用到的釋位次數（含還沒結束、場次消失的設限樣本） */
  samples: number;
  /** samples < MIN_SAMPLES */
  lowData: boolean;
  /** 今天起的場次數 */
  futureSlots: number;
  /** 其中額滿的場次數 */
  fullSlots: number;
  /** 平常就有空位：今天起的場次有 USUALLY_OPEN_SHARE 以上還有名額 */
  usuallyOpen: boolean;
};

export type ReleaseMap = {
  licenseType: string;
  days: number;
  /** 這個照類每個組合多久掃一次（分鐘），所有時間都只能精確到這個尺度 */
  scanMinutes: number;
  minSamples: number;
  usuallyOpenShare: number;
  stations: MapStation[];
};

const round = (x: number | null, digits = 3) => (x === null ? null : Math.round(x * 10 ** digits) / 10 ** digits);

export function releaseMap(
  events: EventRow[],
  slotCounts: SlotCount[],
  licenseType: string,
  now: number,
  days = 30,
): ReleaseMap {
  const scanMinutes = LICENSE_BY_CODE.get(licenseType)?.hot === false ? SCAN_MINUTES.cold : SCAN_MINUTES.hot;
  const byStation = new Map<string, EventRow[]>();
  for (const e of events) {
    if (e.license_type !== licenseType) continue;
    let list = byStation.get(e.dmv_no);
    if (!list) byStation.set(e.dmv_no, (list = []));
    list.push(e);
  }
  const slots = new Map(slotCounts.map((s) => [s.dmv_no, s]));

  const stations = STATIONS.map((st): MapStation => {
    const evs = byStation.get(st.no) ?? [];
    const s = releaseStats(evs, now, days).get(licenseType);
    const released = s?.released ?? 0;
    const byHour = s?.byHour ?? new Array(24).fill(0);
    const peak = released ? byHour.indexOf(Math.max(...byHour)) : null;

    const obs = survivalObs(evs, now, scanMinutes);
    const km = kaplanMeier(obs);
    const sc = slots.get(st.no);
    const futureSlots = Number(sc?.total ?? 0);
    const fullSlots = Number(sc?.full ?? 0);
    const coord = STATION_COORDS[st.no];

    return {
      dmvNo: st.no,
      name: st.name,
      county: st.county,
      lat: coord.lat,
      lng: coord.lng,
      released,
      perDay: round(released / days, 2)!,
      lastReleasedAt: s?.lastReleasedAt ?? null,
      byHour,
      peakHour: peak,
      peakHourShare: peak === null ? null : round(byHour[peak] / released),
      medianFillMinutes: round(s?.medianFillMinutes ?? null, 1),
      openAfter10m: round(survivalAt(km, obs.length, 10, scanMinutes)),
      openAfter1h: round(survivalAt(km, obs.length, 60, scanMinutes)),
      samples: obs.length,
      lowData: obs.length < MIN_SAMPLES,
      futureSlots,
      fullSlots,
      usuallyOpen: futureSlots > 0 && (futureSlots - fullSlots) / futureSlots >= USUALLY_OPEN_SHARE,
    };
  });

  return {
    licenseType,
    days,
    scanMinutes: round(scanMinutes, 2)!,
    minSamples: MIN_SAMPLES,
    usuallyOpenShare: USUALLY_OPEN_SHARE,
    stations,
  };
}
