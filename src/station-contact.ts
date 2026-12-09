/**
 * 每站頁面用的監理站基本資料：把 station-info.ts（開放資料產生、不手改）併進站別對照表。
 * Worker 原型（src/index.ts）與 AWS 版 api（aws/api/src/app.ts）共用，兩邊的回應才會一致。
 */
import type { Station } from './catalogue.ts';
import { STATION_INFO, STATION_INFO_SOURCE } from './station-info.ts';

export { STATION_INFO_SOURCE };

/**
 * 開放資料的電話寫法轉成 tel: 連結：(02)22227835 → tel:+886-2-22227835、(0836)22694 → tel:+886-836-22694。
 * 對不出「(區碼)號碼」格式就回 null，前端只顯示文字、不做成連結，免得撥錯號碼。
 */
export function telUri(phone: string): string | null {
  const m = phone.replace(/[\s-]/g, '').match(/^\(0(\d{1,3})\)(\d{5,8})$/);
  return m ? `tel:+886-${m[1]}-${m[2]}` : null;
}

export type StationWithContact = Station & { phone?: string; tel?: string; fax?: string; area?: string };

/** 站別加上電話（含 tel: 連結）、傳真、所轄區域；對不到開放資料的站原樣回傳 */
export function withContact(station: Station): StationWithContact {
  const info = STATION_INFO[station.no];
  if (!info) return station;
  const tel = telUri(info.phone) ?? undefined;
  return { ...station, phone: info.phone, ...(tel ? { tel } : {}), fax: info.fax, area: info.area };
}

/** 每站頁面的 meta description／og:description，有電話就帶上 */
export function stationDescription(station: Station): string {
  const phone = STATION_INFO[station.no]?.phone;
  return `${station.name}（${station.address}${phone ? `，電話 ${phone}` : ''}）全部照類的考照場次表、目前餘額、釋位歷史統計。資料每分鐘分批抓取自監理服務網，非即時。`;
}
