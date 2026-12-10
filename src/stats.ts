/**
 * 釋位歷史統計。純計算，不碰 IO。
 *
 * 輸入是某一站最近 30 天的事件流（事件只保留 30 天，見 scan.ts），輸出每個照類的：
 *   - 釋位次數、最近一次釋位時間
 *   - 釋位發生的時段分布（台灣時間 0–23 時），回答「通常幾點會有人退考」
 *   - 每日釋位次數（最近 30 天），給前端畫趨勢
 *   - 釋位後再被搶光的中位時間，回答「要多快去搶」
 *
 * 時間解析度受掃描頻率限制：熱門照類約 10 分鐘掃一次，所以「被搶光時間」
 * 的最小單位就是 10 分鐘，低於那個數字的都該讀成「幾乎立刻」。
 */
import type { EventRow } from './db.ts';

const DAY_MS = 24 * 3600 * 1000;
const TW_OFFSET_MS = 8 * 3600 * 1000;

export type TypeStats = {
  licenseType: string;
  released: number;
  filled: number;
  newSlots: number;
  lastReleasedAt: number | null;
  /** 24 格，台灣時間每小時的釋位次數 */
  byHour: number[];
  /** 最近 30 天每日釋位次數，索引 0 = 最早那天，最後一格 = 今天 */
  byDay: number[];
  /** 釋位後被搶光的中位分鐘數；樣本不足時 null */
  medianFillMinutes: number | null;
  /** 參與中位數計算的樣本數 */
  fillSamples: number;
  /** 釋位時刻仍有位（到現在還沒額滿）的次數 */
  stillOpen: number;
};

function median(xs: number[]): number | null {
  if (!xs.length) return null;
  const s = [...xs].sort((a, b) => a - b);
  const mid = Math.floor(s.length / 2);
  return s.length % 2 ? s[mid] : (s[mid - 1] + s[mid]) / 2;
}

const twHour = (t: number) => new Date(t + TW_OFFSET_MS).getUTCHours();
const twDayIndex = (t: number) => Math.floor((t + TW_OFFSET_MS) / DAY_MS);

export function releaseStats(events: EventRow[], now: number, days = 30): Map<string, TypeStats> {
  const out = new Map<string, TypeStats>();
  const today = twDayIndex(now);
  const get = (lt: string) => {
    let s = out.get(lt);
    if (!s) {
      s = {
        licenseType: lt,
        released: 0,
        filled: 0,
        newSlots: 0,
        lastReleasedAt: null,
        byHour: new Array(24).fill(0),
        byDay: new Array(days).fill(0),
        medianFillMinutes: null,
        fillSamples: 0,
        stillOpen: 0,
      };
      out.set(lt, s);
    }
    return s;
  };

  // 事件是 at DESC，先翻成時間順序才能配對「釋出 → 額滿」
  const asc = [...events].sort((a, b) => a.at - b.at || a.id - b.id);
  const open = new Map<string, number>(); // 場次鍵 → 釋位時間
  const fillGaps = new Map<string, number[]>();

  for (const e of asc) {
    const s = get(e.license_type);
    const key = `${e.license_type}|${e.exam_date}|${e.sec_key}`;

    if (e.kind === 'released') {
      s.released++;
      s.lastReleasedAt = e.at;
      s.byHour[twHour(e.at)]++;
      const d = days - 1 - (today - twDayIndex(e.at));
      if (d >= 0 && d < days) s.byDay[d]++;
      open.set(key, e.at);
    } else if (e.kind === 'filled') {
      s.filled++;
      const t0 = open.get(key);
      if (t0 !== undefined) {
        if (!fillGaps.has(e.license_type)) fillGaps.set(e.license_type, []);
        fillGaps.get(e.license_type)!.push((e.at - t0) / 60000);
        open.delete(key);
      }
    } else if (e.kind === 'new') {
      s.newSlots++;
    } else if (e.kind === 'gone' || e.kind === 'decreased') {
      // decreased 代表還有位只是變少，不算被搶光；gone 是場次整個消失，配對作廢
      if (e.kind === 'gone') open.delete(key);
    }
  }

  for (const [lt, gaps] of fillGaps) {
    const s = get(lt);
    s.medianFillMinutes = median(gaps);
    s.fillSamples = gaps.length;
  }
  for (const key of open.keys()) get(key.split('|')[0]).stillOpen++;

  return out;
}

/* ---------- 名額撐多久：不套模型的 Kaplan–Meier ---------- */

/**
 * 每個「照類 × 監理站」多久被掃一次（分鐘）。熱門層 108 組、每分鐘 11 組；冷門層 252 組、每分鐘 3 組
 * （src/scan.ts 與 aws/app/src/dispatcher/plan.ts 的預設值）。和 analysis/demand/analyze.py 的 SCAN_MIN 同一套算法。
 */
export const SCAN_MINUTES = { hot: 108 / 11, cold: 252 / 3 } as const;

/**
 * 一次釋位的觀察結果，單位是「掃描次數」。
 *   - filled = true：第 k 次掃描時發現被搶光（事件）。
 *   - filled = false：到第 k 次掃描都還有位，之後不知道（設限）——場次整個消失（gone）或到現在還開著。
 */
export type SurvivalObs = { k: number; filled: boolean };

/**
 * 把事件流配成「釋位 → 下一個同場次的 filled／gone」，換算成掃描次數。
 * 規則照 analysis/demand/analyze.py 的 pairs()：
 *   - filled：k = max(1, round(間隔 / 掃描間隔))
 *   - gone：場次消失不代表被搶光，當成設限；k 取 filled 的算法再減一（最後一次確定還有位的掃描）
 *   - 到 now 還沒配到的：設限，k = floor(間隔 / 掃描間隔)
 * events 的順序不拘；跨照類、跨站都可以混在一起，鍵含 dmv_no 與照類。
 */
export function survivalObs(events: EventRow[], now: number, scanMinutes: number): SurvivalObs[] {
  const scanMs = scanMinutes * 60000;
  const asc = [...events].sort((a, b) => a.at - b.at || a.id - b.id);
  const open = new Map<string, number>();
  const out: SurvivalObs[] = [];
  for (const e of asc) {
    const key = `${e.dmv_no}|${e.license_type}|${e.exam_date}|${e.sec_key}`;
    if (e.kind === 'released') {
      open.set(key, e.at);
    } else if (e.kind === 'filled' || e.kind === 'gone') {
      const t0 = open.get(key);
      if (t0 === undefined) continue;
      open.delete(key);
      const k = Math.max(1, Math.round((e.at - t0) / scanMs));
      out.push(e.kind === 'filled' ? { k, filled: true } : { k: k - 1, filled: false });
    }
  }
  for (const t0 of open.values()) out.push({ k: Math.max(0, Math.floor((now - t0) / scanMs)), filled: false });
  return out;
}

/**
 * 離散 Kaplan–Meier，和 analysis/demand/model.py 的 kaplan_meier() 相同：
 * 回傳陣列 s，s[j] = 釋位後第 j 次掃描時仍有位的比例（s[0] = 1）。不假設任何分布。
 * 沒有樣本時回傳 [1]。
 */
export function kaplanMeier(obs: SurvivalObs[]): number[] {
  const out = [1];
  if (!obs.length) return out;
  const maxK = Math.max(...obs.map((o) => o.k));
  let s = 1;
  for (let j = 1; j <= maxK; j++) {
    let atRisk = 0;
    let events = 0;
    for (const o of obs) {
      if (o.k >= j) atRisk++;
      if (o.filled && o.k === j) events++;
    }
    if (atRisk) s *= 1 - events / atRisk;
    out.push(s);
  }
  return out;
}

/**
 * 釋位後 minutes 分鐘仍有位的比例。換算成「第 floor(minutes / 掃描間隔) 次掃描」去查 KM 曲線。
 *   - 掃描間隔比 minutes 還長（例如冷門照類問 10 分鐘）：量不到，回 null。
 *   - 沒有樣本：回 null。
 *   - 超出曲線尾端（所有樣本都在那之前結束）：沿用最後一格，和 KM 的慣例相同。
 */
export function survivalAt(km: number[], obsCount: number, minutes: number, scanMinutes: number): number | null {
  if (!obsCount) return null;
  const j = Math.floor(minutes / scanMinutes + 1e-9);
  if (j < 1) return null;
  return km[Math.min(j, km.length - 1)];
}
