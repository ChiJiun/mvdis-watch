/**
 * 36 個監理站的經緯度，給「釋位地圖」(public/map.html) 畫點用。靜態寫死，執行期不呼叫任何地理編碼服務。
 *
 * 來源：OpenStreetMap（© OpenStreetMap contributors，ODbL 1.0，https://www.openstreetmap.org/copyright），
 * 2026-12-10 以 Nominatim 搜尋 API 一次性查詢（每筆間隔 1.3 秒，共約 45 次），先查站名、查不到或落在別的縣市
 * 才改查 src/catalogue.ts 的地址，每筆都人工核對過鄉鎮區。小數取到第 4 位（約 10 公尺）。
 *
 * precision 說明這個點是怎麼來的：
 *   - poi：OSM 上就有這個監理站（office=government 之類）
 *   - stop：OSM 沒有這個站，用站名同名、位在同一條路上的公車站「監理站」
 *   - road：前兩者都沒有，用地址所在路段（誤差在 1 公里內）
 * 地圖比例尺約每像素 1 公里，以上三種精度在圖上分不出差別。要更新時重查後直接改本檔。
 */

export type StationCoord = { lat: number; lng: number; precision: 'poi' | 'stop' | 'road' };

export const STATION_COORDS_SOURCE = {
  name: 'OpenStreetMap',
  license: 'ODbL 1.0',
  licenseUrl: 'https://www.openstreetmap.org/copyright',
  attribution: '© OpenStreetMap contributors',
  fetchedAt: '2026-12-10',
} as const;

/** 以 dmvNo 為鍵，36 站全部都有 */
export const STATION_COORDS: Record<string, StationCoord> = {
  '21': { lat: 25.0951, lng: 121.5141, precision: 'stop' }, // 士林監理站
  '25': { lat: 25.0891, lng: 121.6968, precision: 'poi' }, // 基隆監理站
  '26': { lat: 24.4469, lng: 118.4176, precision: 'stop' }, // 金門監理站
  '28': { lat: 26.1484, lng: 119.9209, precision: 'poi' }, // 連江監理站
  '40': { lat: 25.0092, lng: 121.4188, precision: 'poi' }, // 臺北區監理所
  '41': { lat: 25.0066, lng: 121.4758, precision: 'poi' }, // 板橋監理站
  '43': { lat: 24.6939, lng: 121.7690, precision: 'poi' }, // 宜蘭監理站
  '44': { lat: 23.9609, lng: 121.5865, precision: 'poi' }, // 花蓮監理站
  '45': { lat: 23.3474, lng: 121.3178, precision: 'poi' }, // 玉里監理分站
  '46': { lat: 25.0818, lng: 121.4716, precision: 'stop' }, // 蘆洲監理站
  '50': { lat: 24.8224, lng: 121.0787, precision: 'poi' }, // 新竹區監理所
  '51': { lat: 24.8115, lng: 120.9819, precision: 'stop' }, // 新竹市監理站
  '52': { lat: 24.9790, lng: 121.3028, precision: 'poi' }, // 桃園監理站
  '53': { lat: 24.9597, lng: 121.2243, precision: 'poi' }, // 中壢監理站
  '54': { lat: 24.5670, lng: 120.8098, precision: 'stop' }, // 苗栗監理站
  '60': { lat: 24.1539, lng: 120.5730, precision: 'poi' }, // 臺中區監理所
  '61': { lat: 24.1611, lng: 120.6923, precision: 'stop' }, // 臺中市監理站
  '62': { lat: 23.9513, lng: 120.9717, precision: 'poi' }, // 埔里監理分站
  '63': { lat: 24.2472, lng: 120.7316, precision: 'poi' }, // 豐原監理站
  '64': { lat: 24.0372, lng: 120.5354, precision: 'stop' }, // 彰化監理站
  '65': { lat: 23.9334, lng: 120.7013, precision: 'poi' }, // 南投監理站
  '70': { lat: 23.4557, lng: 120.2834, precision: 'poi' }, // 嘉義區監理所
  '71': { lat: 23.7210, lng: 120.2547, precision: 'road' }, // 東勢監理分站
  '72': { lat: 23.6991, lng: 120.5291, precision: 'poi' }, // 雲林監理站
  '73': { lat: 23.3087, lng: 120.3225, precision: 'road' }, // 新營監理站
  '74': { lat: 22.9816, lng: 120.2193, precision: 'poi' }, // 臺南監理站
  '75': { lat: 23.1907, lng: 120.2491, precision: 'poi' }, // 麻豆監理站
  '76': { lat: 23.4996, lng: 120.4539, precision: 'poi' }, // 嘉義市監理站
  '30': { lat: 22.7306, lng: 120.3185, precision: 'poi' }, // 高雄市區監理所
  '31': { lat: 22.6358, lng: 120.3172, precision: 'poi' }, // 苓雅監理站
  '33': { lat: 22.9013, lng: 120.4771, precision: 'poi' }, // 旗山監理站
  '80': { lat: 22.6152, lng: 120.3357, precision: 'poi' }, // 高雄區監理所
  '81': { lat: 22.7536, lng: 121.1319, precision: 'poi' }, // 臺東監理站
  '82': { lat: 22.6926, lng: 120.4893, precision: 'poi' }, // 屏東監理站
  '83': { lat: 22.0076, lng: 120.7437, precision: 'poi' }, // 恆春監理分站
  '84': { lat: 23.5590, lng: 119.6011, precision: 'poi' }, // 澎湖監理站
};
