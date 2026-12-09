/**
 * 監理站基本資料（src/station-contact.ts）的純函式測試，不需要資料庫。
 * /api/station 與每站頁面上的整合行為在 api.test.ts（和原型逐欄比對＋AWS 版自己的斷言）。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { STATIONS, type Station } from '../../../src/catalogue.ts';
import { STATION_INFO } from '../../../src/station-info.ts';
import { stationDescription, telUri, withContact } from '../../../src/station-contact.ts';

test('telUri：開放資料的「(區碼)號碼」轉成國際格式的 tel: 連結', () => {
  assert.equal(telUri('(02)22227835'), 'tel:+886-2-22227835');
  assert.equal(telUri('(037)331806'), 'tel:+886-37-331806');
  assert.equal(telUri('(082)332407'), 'tel:+886-82-332407');
  assert.equal(telUri('(0836)22694'), 'tel:+886-836-22694', '馬祖四碼區碼');
  assert.equal(telUri(' (02) 2222-7835 '), 'tel:+886-2-22227835', '空白與連字號不影響');
});

test('telUri：對不出格式就回 null，不猜號碼', () => {
  for (const s of ['', '-', '22227835', '(02)123', '02-22227835', '(02)22227835#123', '(02)22227835、22227836']) {
    assert.equal(telUri(s), null, s);
  }
});

test('36 站都有電話、傳真、所轄區域，電話都轉得出 tel: 連結', () => {
  assert.equal(STATIONS.length, 36);
  for (const s of STATIONS) {
    const c = withContact(s);
    assert.ok(c.phone && c.fax && c.area, `${s.no} ${s.name} 缺資料`);
    assert.match(c.tel ?? '', /^tel:\+886-\d{1,3}-\d{5,8}$/, `${s.no} ${s.name} 的電話 ${c.phone}`);
  }
  assert.deepEqual(Object.keys(STATION_INFO).sort(), STATIONS.map((s) => s.no).sort(), '沒有多出 catalogue 以外的站號');
});

test('withContact：站別原有欄位不變，只多出四欄；對不到資料的站原樣回傳', () => {
  const s41 = STATIONS.find((s) => s.no === '41')!;
  const c = withContact(s41);
  assert.deepEqual(c, { ...s41, phone: '(02)22227835', tel: 'tel:+886-2-22227835', fax: '(02)22214935', area: STATION_INFO['41'].area });
  assert.notEqual(c, s41, '不改到共用的 catalogue 物件');
  assert.ok(!('phone' in s41));

  const ghost: Station = { ...s41, no: '99', name: '不存在站' };
  assert.equal(withContact(ghost), ghost);
});

test('stationDescription：有電話就帶上，沒有就維持原本的說明', () => {
  const s41 = STATIONS.find((s) => s.no === '41')!;
  assert.match(stationDescription(s41), /^板橋監理站（.+，電話 \(02\)22227835）全部照類/);
  const ghost: Station = { ...s41, no: '99', name: '不存在站' };
  assert.equal(stationDescription(ghost), `不存在站（${s41.address}）全部照類的考照場次表、目前餘額、釋位歷史統計。資料每分鐘分批抓取自監理服務網，非即時。`);
});
