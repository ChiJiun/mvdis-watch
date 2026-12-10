/**
 * 公開 API 與儀表板頁的 HTTP 處理器，對應原型 src/index.ts 的 fetch()。
 *
 * 和原型的差異（刻意的）：
 *   - 原型在 Worker 裡用 Cache API 做 30 秒邊緣快取；AWS 版交給 CloudFront，
 *     這裡只負責帶 `Cache-Control: public, max-age=30`，自己不做行程內快取
 *     （E1 實驗要量的就是打到 ASG 的負載，行程內快取會讓 ASG 量不到壓力）。
 *   - 不移植 /api/subscriptions*、/api/scan（訂閱推播與掃描在 AWS 版由 notifier／dispatcher 負責）。
 *   - 原型的 last_tick 存在 scan_state；AWS 版改從 scan_log 推導，見 queries.ts 的 queryLastTick。
 *   - 參數格式錯誤時回 400，而不是讓 Postgres 的型別轉換錯誤變成 500
 *     （SQLite 的 exam_date 是 TEXT，原型拿任何字串比較都不會出錯）。
 *   - 未預期錯誤回 500 但不把內部錯誤訊息回給呼叫端，只寫進 log。
 *   - 唯一的例外是 /api/release-map：它要掃某照類全部站 30 天的事件，所以除了 10 分鐘的 Cache-Control，
 *     每個行程另外把結果記 10 分鐘（同照類同時進來的請求共用一次查詢）。單機部署前面沒有 CloudFront，
 *     沒有這層的話每次開地圖都會打一次大查詢。原型那邊由 Cache API 依同一個 max-age 處理。
 */
import type { IncomingMessage, ServerResponse } from 'node:http';
import { LICENSE_TYPES, LICENSE_BY_CODE, OFFICES, STATIONS, STATION_BY_NO, OFFICE_BY_LV1 } from '../../../src/catalogue.ts';
import { STATION_INFO_SOURCE, stationDescription, withContact } from '../../../src/station-contact.ts';
import { releaseStats } from '../../../src/stats.ts';
import { releaseMap } from '../../../src/release-map.ts';
import { STATION_COORDS_SOURCE } from '../../../src/station-coords.ts';
import type { Queryable } from './db.ts';
import {
  queryAvailable,
  queryCombo,
  queryEvents,
  queryLastTick,
  queryOverview,
  queryReleaseMapEvents,
  querySlotCounts,
  queryStationEvents,
  queryStationScanLog,
  queryStationSlots,
  scanHealth,
} from './queries.ts';
import { STATIC } from './static.gen.ts';

/** 公開 GET 的快取秒數（CloudFront 依這個值快取） */
const PUBLIC_TTL = 30;
/** 檔名帶版本號的第三方檔案，內容不會變，可以讓瀏覽器與 CDN 長期快取 */
const VENDOR_TTL = 31_536_000;
const STATS_DAYS = 30;
/** /api/release-map 的快取秒數：要掃全部站 30 天的事件，而釋位統計 10 分鐘內也不會有感的變化 */
const RELEASE_MAP_TTL = 600;

const CORS = { 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Methods': 'GET, OPTIONS' };

type Headers = Record<string, string>;
type Reply = { status: number; headers: Headers; body: string };

const json = (data: unknown, status = 200, extra: Headers = {}): Reply => ({
  status,
  headers: { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store', ...extra },
  body: JSON.stringify(data),
});

/** 公開、可被任何網站 fetch、可快取的 JSON */
const publicJson = (data: unknown, status = 200) =>
  json(data, status, { ...CORS, 'Cache-Control': `public, max-age=${PUBLIC_TTL}` });

/** 行程內的 /api/release-map 快取：照類 → 結果。失敗不快取。 */
type MapMemo = Map<string, { until: number; data: Promise<unknown> }>;

/** 純文字回應；和原型一樣不帶 Cache-Control（404 交給 CloudFront 的錯誤快取設定處理） */
const text = (body: string, status: number, extra: Headers = {}): Reply => ({
  status,
  headers: { 'Content-Type': 'text/plain; charset=utf-8', ...extra },
  body,
});

const escapeHtml = (s: string) =>
  s.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]!);

/** 台灣日期 YYYY-MM-DD，和原型 src/scan.ts 的 todayIso 相同（不 import scan.ts，免得把爬蟲程式打包進來） */
export function todayIso(now: number = Date.now()): string {
  return new Date(now + 8 * 3600 * 1000).toISOString().slice(0, 10);
}

/**
 * 原型的寫法是 `q.get(x) ? Number(q.get(x)) : 預設值`；這裡另外擋掉 NaN，免得拼出 `LIMIT NaN`。
 * ±Infinity（例如 `limit=1e400`）照原型保留，交給 queries.ts 夾到上下限。
 */
function numParam(q: URLSearchParams, name: string, fallback: number): number {
  const raw = q.get(name);
  if (!raw) return fallback;
  const n = Number(raw);
  return Number.isNaN(n) ? fallback : n;
}

/** 合法的 `YYYY-MM-DD`；年份 0000 擋掉，Postgres 的 DATE 沒有西元 0 年 */
function isIsoDate(s: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(s) || s.startsWith('0000')) return false;
  const d = new Date(`${s}T00:00:00Z`);
  return !Number.isNaN(d.getTime()) && d.toISOString().slice(0, 10) === s;
}

/**
 * Postgres 的 TEXT 不能含 NUL（直接報錯 22021 → 500）；原型的 SQLite 可以，只是比對不到任何列。
 * 參數裡有 NUL 時就照原型的結果回空陣列，不送進資料庫。
 */
const hasNul = (...vals: Array<string | null | undefined>) => vals.some((v) => v?.includes('\0'));

/**
 * 健康檢查：用 getDb 拿到的連線跑 `SELECT 1`。成功結果快取 cacheMs 毫秒；
 * 同時進來的多個檢查共用同一次查詢，不會在負載高時自己再疊一層壓力。失敗不快取，下一次立刻重查。
 */
export function createHealthCheck(getDb: () => Promise<Queryable>, cacheMs = 0, now: () => number = Date.now) {
  let okUntil = 0;
  let inflight: Promise<void> | null = null;
  return (): Promise<void> => {
    if (now() < okUntil) return Promise.resolve();
    inflight ??= (async () => {
      const db = await getDb();
      await db.query('SELECT 1');
      okUntil = now() + cacheMs;
    })().finally(() => {
      inflight = null;
    });
    return inflight;
  };
}

export type AppOptions = {
  /** 取得 API 查詢用的資料庫連線池；第一次呼叫才建立（AWS 上要先讀 Secrets Manager） */
  getDb: () => Promise<Queryable>;
  /** /healthz 用的檢查；沒給就用 getDb 的連線池、不快取（正式環境由 server.ts 給獨立連線池版本） */
  healthCheck?: () => Promise<void>;
  /** 對外網址，給每站頁面的 canonical／og:url 與 sitemap 用；沒設就從請求標頭推 */
  publicOrigin?: string;
  now?: () => number;
};

/* ---------- 公開 GET 端點 ---------- */

async function publicApi(p: string, q: URLSearchParams, db: Queryable, now: number, memo: MapMemo): Promise<Reply | null> {
  const today = todayIso(now);

  if (p === '/api') {
    return publicJson({
      name: 'mvdis-watch',
      description: '監理站考照場次餘額的公開 JSON API。資料每分鐘分批抓取自監理服務網，非即時，僅供參考。',
      cacheSeconds: PUBLIC_TTL,
      endpoints: {
        '/api/meta': '站別、照類對照與掃描健康度',
        '/api/available': '目前有餘額的場次。參數：dmvNo, licenseType, county, lv1, from, to, weekendOnly=1, minQuota, limit',
        '/api/overview': '每個「監理站 × 照類」目前有位的場次數與名額數',
        '/api/station?dmvNo=41': '單一監理站的基本資料（電話、傳真、所轄區域）、完整場次表（含額滿）、每照類的釋位統計與最近事件',
        '/api/slots?licenseType=3&dmvNo=41': '單一「照類 × 監理站」的完整場次表',
        '/api/events': '最近的變化事件流。參數：kind, limit',
        '/api/release-map?licenseType=3': '釋位地圖：某照類每站最近 30 天的釋位次數、尖峰小時、名額撐多久（釋位後 10 分鐘／1 小時仍有位的比例）與座標',
      },
      source: 'https://www.mvdis.gov.tw/m3-emv-trn/exm/locations',
    });
  }

  if (p === '/api/meta') {
    const [health, lastTick] = await Promise.all([scanHealth(db), queryLastTick(db)]);
    return publicJson({
      licenseTypes: LICENSE_TYPES,
      offices: OFFICES,
      stations: STATIONS,
      today,
      health,
      lastTick,
      serverTime: now,
    });
  }

  if (p === '/api/available') {
    const county = q.get('county') ?? undefined;
    const lv1 = q.get('lv1') ?? undefined;
    // 縣市與所別都是前端概念，轉成實際的 dmvNo 清單再查
    let dmvNos: string[] | undefined;
    if (county) dmvNos = STATIONS.filter((s) => s.county === county).map((s) => s.no);
    else if (lv1) dmvNos = STATIONS.filter((s) => s.lv1 === lv1).map((s) => s.no);

    // 原型：沒給 from 就用今天；給了空字串就是不設下限
    const from = q.get('from') ?? today;
    const to = q.get('to') ?? undefined;
    for (const [name, v] of [['from', from], ['to', to]] as const) {
      if (v && !isIsoDate(v)) return publicJson({ error: `${name} 需為 YYYY-MM-DD` }, 400);
    }

    if (hasNul(q.get('dmvNo'), q.get('licenseType'))) return publicJson({ rows: [], at: now });

    const rows = await queryAvailable(
      db,
      {
        dmvNo: q.get('dmvNo') ?? undefined,
        licenseType: q.get('licenseType') ?? undefined,
        from,
        to,
        weekendOnly: q.get('weekendOnly') === '1',
        minQuota: numParam(q, 'minQuota', 1),
        limit: numParam(q, 'limit', 300),
      },
      dmvNos,
    );
    return publicJson({ rows, at: now });
  }

  // 分區總覽卡片與各篩選項目的數量。刻意不吃篩選條件（同原型）。
  if (p === '/api/overview') {
    return publicJson({ rows: await queryOverview(db, today), at: now });
  }

  if (p === '/api/events') {
    if (hasNul(q.get('kind'))) return publicJson({ rows: [], at: now });
    const rows = await queryEvents(db, q.get('kind'), numParam(q, 'limit', 80));
    return publicJson({ rows, at: now });
  }

  if (p === '/api/slots') {
    const licenseType = q.get('licenseType');
    const dmvNo = q.get('dmvNo');
    if (!licenseType || !dmvNo) return publicJson({ error: '需要 licenseType 與 dmvNo' }, 400);
    if (hasNul(licenseType, dmvNo)) return publicJson({ rows: [], at: now });
    return publicJson({ rows: await queryCombo(db, licenseType, dmvNo), at: now });
  }

  // 釋位地圖：一個照類、全部監理站的 30 天彙總（計算在 src/release-map.ts）
  if (p === '/api/release-map') {
    const licenseType = q.get('licenseType') || '3';
    if (!LICENSE_BY_CODE.has(licenseType)) return publicJson({ error: 'licenseType 請參考 /api/meta' }, 400);
    let hit = memo.get(licenseType);
    if (!hit || hit.until <= now) {
      const data = (async () => {
        const since = now - STATS_DAYS * 24 * 3600 * 1000;
        const [events, counts] = await Promise.all([
          queryReleaseMapEvents(db, licenseType, since),
          querySlotCounts(db, licenseType, today),
        ]);
        return {
          ...releaseMap(events, counts, licenseType, now, STATS_DAYS),
          licenseTypes: LICENSE_TYPES,
          coordsSource: STATION_COORDS_SOURCE,
          cacheSeconds: RELEASE_MAP_TTL,
          at: now,
        };
      })();
      hit = { until: now + RELEASE_MAP_TTL * 1000, data };
      memo.set(licenseType, hit);
      data.catch(() => memo.get(licenseType) === hit && memo.delete(licenseType));
    }
    return json(await hit.data, 200, { ...CORS, 'Cache-Control': `public, max-age=${RELEASE_MAP_TTL}` });
  }

  // 每站頁面的一次到位資料：完整場次表（含額滿）、每照類釋位統計、最近事件、掃描健康度
  if (p === '/api/station') {
    const dmvNo = q.get('dmvNo') ?? '';
    const station = STATION_BY_NO.get(dmvNo);
    if (!station) return publicJson({ error: '找不到這個監理站，dmvNo 請參考 /api/meta' }, 404);
    const since = now - STATS_DAYS * 24 * 3600 * 1000;
    const [slots, events, scanLog, lastTick] = await Promise.all([
      queryStationSlots(db, dmvNo, today),
      queryStationEvents(db, dmvNo, since),
      queryStationScanLog(db, dmvNo),
      queryLastTick(db),
    ]);
    const stats = [...releaseStats(events, now, STATS_DAYS).values()];
    return publicJson({
      station: withContact(station),
      stationInfoSource: STATION_INFO_SOURCE,
      office: OFFICE_BY_LV1.get(station.lv1) ?? null,
      licenseTypes: LICENSE_TYPES,
      today,
      slots,
      stats,
      statsDays: STATS_DAYS,
      events: events.slice(0, 200),
      scanLog,
      lastTick,
      at: now,
    });
  }

  return null;
}

/* ---------- 頁面 ---------- */

function staticFile(name: string, req: IncomingMessage, maxAge = PUBLIC_TTL): Reply {
  const f = STATIC[name];
  const headers = { 'Content-Type': f.type, 'Cache-Control': `public, max-age=${maxAge}`, ETag: f.etag };
  // CloudFront 壓縮時會把 ETag 改成弱 ETag（W/"…"），瀏覽器也可能一次帶多個；比對時都要認得
  const inm = (req.headers['if-none-match'] ?? '').split(',').map((t) => t.trim().replace(/^W\//, ''));
  if (inm.includes(f.etag) || inm.includes('*')) return { status: 304, headers, body: '' };
  return { status: 200, headers, body: f.body };
}

/** 拿 station.html 注入標題與 OG 標籤（同原型的 stationPage） */
function stationPage(dmvNo: string, origin: string): Reply {
  const station = STATION_BY_NO.get(dmvNo);
  if (!station) return text('找不到這個監理站', 404);

  const title = `${station.name} 考照場次餘額`;
  const desc = stationDescription(station);
  const url = escapeHtml(`${origin}/station/${dmvNo}`);
  const head = [
    `<title>${escapeHtml(title)}</title>`,
    `<meta name="description" content="${escapeHtml(desc)}" />`,
    `<link rel="canonical" href="${url}" />`,
    `<meta property="og:type" content="website" />`,
    `<meta property="og:title" content="${escapeHtml(title)}" />`,
    `<meta property="og:description" content="${escapeHtml(desc)}" />`,
    `<meta property="og:url" content="${url}" />`,
    `<meta name="twitter:card" content="summary" />`,
  ].join('\n');

  return {
    status: 200,
    // 頁面殼是靜態的，資料由 /api/station 帶；殼本身可以快很久（同原型）
    headers: { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'public, max-age=300' },
    body: STATIC['station.html'].body.replace('<!--HEAD-->', head),
  };
}

function sitemap(origin: string): Reply {
  const urls = ['/', '/map.html', ...STATIONS.map((s) => `/station/${s.no}`)]
    .map((p) => `  <url><loc>${escapeHtml(origin + p)}</loc><changefreq>hourly</changefreq></url>`)
    .join('\n');
  return {
    status: 200,
    headers: { 'Content-Type': 'application/xml; charset=utf-8', 'Cache-Control': 'public, max-age=86400' },
    body: `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${urls}\n</urlset>\n`,
  };
}

function robots(origin: string): Reply {
  return text(`User-agent: *\nAllow: /\nDisallow: /api/\nSitemap: ${origin}/sitemap.xml\n`, 200, {
    'Cache-Control': 'public, max-age=86400',
  });
}

/**
 * 對外網址，會被寫進 HTML 與 sitemap、再被 CloudFront 快取（sitemap 快取一天）。
 * **部署時應設 PUBLIC_ORIGIN**（`https://<CloudFront 網域>`）：CloudFront→ALB 走 http，
 * X-Forwarded-Proto 會是 http；Host 是 CloudFront 還是 ALB 的網域取決於快取／origin request policy。
 *
 * 沒設時的退路只看 Host，不信任 X-Forwarded-Host——它不在 CloudFront 的快取鍵裡，
 * 若 origin request policy 轉送了它，任何人都能用一個請求把假網域寫進快取。
 * Host 也只接受長得像主機名稱的值，其他一律退回 localhost。
 */
function originOf(req: IncomingMessage, configured?: string): string {
  if (configured) return configured.replace(/\/+$/, '');
  const first = (v: string | string[] | undefined) => (Array.isArray(v) ? v[0] : v)?.split(',')[0].trim();
  const proto = first(req.headers['x-forwarded-proto']) === 'https' ? 'https' : 'http';
  const host = first(req.headers.host) || '';
  return `${proto}://${/^[A-Za-z0-9.-]+(:\d{1,5})?$/.test(host) ? host : 'localhost'}`;
}

/* ---------- 路由 ---------- */

async function route(req: IncomingMessage, opts: AppOptions): Promise<Reply> {
  let url: URL;
  try {
    url = new URL(req.url ?? '/', 'http://localhost');
  } catch {
    // 例如 absolute-form 的壞網址 `GET http://[/api/meta`
    return text('Bad request', 400);
  }
  const p = url.pathname;
  const q = url.searchParams;
  const isGet = req.method === 'GET' || req.method === 'HEAD';

  if (req.method === 'OPTIONS' && p.startsWith('/api/')) return { status: 204, headers: CORS, body: '' };

  // ALB 健康檢查：連得到 DB 才算健康，否則讓 ALB 把這台摘掉
  if (p === '/healthz') {
    try {
      await (opts.healthCheck ?? defaultHealthCheck(opts))();
      return json({ ok: true });
    } catch (e) {
      console.error('healthz: db unavailable:', e instanceof Error ? e.message : e);
      return json({ ok: false, error: 'database unavailable' }, 503);
    }
  }

  if (p === '/api' || p.startsWith('/api/')) {
    if (isGet) {
      const res = await publicApi(p, q, await opts.getDb(), (opts.now ?? Date.now)(), mapMemoOf(opts));
      if (res) return res;
    }
    return json({ error: 'not found' }, 404);
  }

  if (!isGet) return text('Method not allowed', 405, { Allow: 'GET, HEAD' });

  if (p === '/sitemap.xml') return sitemap(originOf(req, opts.publicOrigin));
  if (p === '/robots.txt') return robots(originOf(req, opts.publicOrigin));

  const station = p.match(/^\/station\/(\d{2})\/?$/);
  if (station) return stationPage(station[1], originOf(req, opts.publicOrigin));

  if (p === '/' || p === '/index.html') return staticFile('index.html', req);
  // 原型的 station.js 也支援 /station.html?no=41 這種舊網址
  const name = p.slice(1);
  if (
    name === 'station.html' || name === 'app.js' || name === 'station.js' || name === 'style.css' || name === 'aura.js' ||
    name === 'map.html' || name === 'map.js'
  ) {
    return staticFile(name, req);
  }
  if (name === 'vendor/shaders-4.0.7.js' || name === 'vendor/shaders-4.0.7.LICENSE.txt') {
    return staticFile(name, req, VENDOR_TTL);
  }

  return text('Not found', 404);
}

const mapMemos = new WeakMap<AppOptions, MapMemo>();
function mapMemoOf(opts: AppOptions): MapMemo {
  let m = mapMemos.get(opts);
  if (!m) mapMemos.set(opts, (m = new Map()));
  return m;
}

const defaultChecks = new WeakMap<AppOptions, () => Promise<void>>();
function defaultHealthCheck(opts: AppOptions) {
  let check = defaultChecks.get(opts);
  if (!check) defaultChecks.set(opts, (check = createHealthCheck(opts.getDb)));
  return check;
}

/**
 * 錯誤只記一行。過載時每個 500 都會進來，pg 的錯誤物件印出來有二十幾行，
 * stderr 接 pipe（systemd journal）時是同步寫，會反過來卡住 event loop。
 */
function logFailure(req: IncomingMessage, e: unknown) {
  const err = e as { code?: string; message?: string };
  const url = (req.url ?? '').slice(0, 300);
  console.error(`${req.method} ${url} failed: ${err?.code ?? '-'} ${err?.message ?? String(e)}`);
}

export function createHandler(opts: AppOptions) {
  return async (req: IncomingMessage, res: ServerResponse): Promise<void> => {
    let reply: Reply;
    try {
      reply = await route(req, opts);
    } catch (e) {
      logFailure(req, e);
      reply = json({ error: 'internal error' }, 500);
    }
    // 204 不得帶 Content-Length（RFC 9110 §8.6）；304 也沒有內容，交給 Node 處理
    if (reply.status === 204 || reply.status === 304) {
      res.writeHead(reply.status, reply.headers);
      res.end();
      return;
    }
    const body = Buffer.from(reply.body, 'utf8');
    res.writeHead(reply.status, { ...reply.headers, 'Content-Length': String(body.length) });
    res.end(req.method === 'HEAD' ? undefined : body);
  };
}
