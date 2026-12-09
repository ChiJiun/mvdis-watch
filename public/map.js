/**
 * 釋位地圖：/api/release-map 的資料畫在內嵌 SVG 的台灣輪廓上。不載入任何外部圖磚或地圖套件。
 *
 * 視覺編碼（說明文字在 map.html 的「怎麼看」）：
 *   - 圓點面積 ∝ 每天平均釋位次數
 *   - 顏色 = 釋位後 1 小時仍有位的比例，分三段（< 20% 紅、20–50% 橘、≥ 50% 綠），量不到是灰
 *   - 外圈虛線 = 平常就有空位（今天起的場次一半以上還有名額）
 *   - 空心 = 樣本少於 minSamples
 *
 * 選的照類放在 ?type=，可直接分享；預設普通重型機車（釋位有九成以上是它）。
 *
 * 文案只講「多常釋位」與「名額撐多久」，不講「搶到機率」：我們不知道同時有多少人在搶。
 */
const DEFAULT_TYPE = '3';
const NS = 'http://www.w3.org/2000/svg';
const $ = (s) => document.querySelector(s);
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
const pct = (x) => (x === null || x === undefined ? '—' : `${Math.round(x * 100)}%`);
const shortType = (t) => (t?.name ?? '').replace(' (50cc以下)', '');
/** 尖峰小時占全部釋位不到這個比例，就當作「時段分散」，不硬報一個小時（24 小時平均分是 4%） */
const PEAK_MIN_SHARE = 0.15;
const hasPeak = (s) => s.released > 0 && s.peakHour !== null && s.peakHourShare >= PEAK_MIN_SHARE;
const hourLabel = (h) => (h === null || h === undefined ? '—' : `${String(h).padStart(2, '0')} 時`);

let activeType = new URLSearchParams(location.search).get('type') || DEFAULT_TYPE;
let data = null;
let selected = null;
let sortKey = 'perDay';
let sortDir = -1;
let loadSeq = 0;

/* ---------- 地理：投影與示意輪廓 ---------- */

/**
 * 主圖範圍：台灣本島與澎湖。金門、連江離得太遠，放在左上角的小框裡（各自用同樣的比例尺，只是平移）。
 * 等距圓柱投影，經度乘上 cos(23.7°) 讓形狀不會被拉寬；這個尺度下誤差肉眼看不出來。
 */
const K = 170; // 每緯度幾個 SVG 單位
const COS = Math.cos((23.7 * Math.PI) / 180);
const MAIN = { lng0: 119.25, lat0: 25.42, x0: 0, y0: 0 };
const W = Math.round((122.08 - MAIN.lng0) * COS * K);
const H = Math.round((MAIN.lat0 - 21.85) * K);
const INSETS = {
  kinmen: { label: '金門', lng0: 118.18, lat0: 24.56, x0: 8, y0: 8, w: 66, h: 40 },
  matsu: { label: '連江（馬祖）', lng0: 119.86, lat0: 26.21, x0: 8, y0: 66, w: 66, h: 40 },
};
const insetOf = (s) => (s.county === '金門縣' ? INSETS.kinmen : s.county === '連江縣' ? INSETS.matsu : null);

function project(lng, lat, frame = MAIN) {
  return [frame.x0 + (lng - frame.lng0) * COS * K, frame.y0 + (frame.lat0 - lat) * K];
}

/*
 * 示意輪廓：沿海岸線取的轉折點（經度, 緯度），約 2–5 公里一點，只求認得出形狀與定位，不是測繪資料。
 * 由公開的地名經緯度（富貴角、三貂角、鵝鑾鼻、貓鼻頭等海角與沿海鄉鎮）連成，未取自任何圖資。
 */
const TAIWAN = [
  [121.537, 25.299], [121.58, 25.285], [121.64, 25.235], [121.69, 25.215], [121.745, 25.16], [121.81, 25.13],
  [121.92, 25.13], [122.0, 25.01], [121.93, 24.94], [121.86, 24.87], [121.83, 24.76], [121.855, 24.66],
  [121.875, 24.595], [121.82, 24.5], [121.79, 24.4], [121.755, 24.3], [121.68, 24.19], [121.63, 24.07],
  [121.62, 23.98], [121.57, 23.8], [121.53, 23.62], [121.48, 23.45], [121.43, 23.3], [121.37, 23.12],
  [121.3, 22.98], [121.2, 22.82], [121.13, 22.73], [121.02, 22.6], [120.93, 22.42], [120.89, 22.3],
  [120.87, 22.15], [120.86, 22.03], [120.84, 21.9], [120.78, 21.93], [120.72, 21.94], [120.7, 22.05],
  [120.68, 22.17], [120.62, 22.3], [120.56, 22.38], [120.47, 22.45], [120.39, 22.5], [120.3, 22.56],
  [120.27, 22.62], [120.27, 22.71], [120.22, 22.8], [120.17, 22.9], [120.14, 23.0], [120.09, 23.08],
  [120.05, 23.15], [120.1, 23.27], [120.12, 23.38], [120.14, 23.47], [120.15, 23.58], [120.2, 23.7],
  [120.24, 23.8], [120.3, 23.92], [120.36, 24.02], [120.42, 24.12], [120.49, 24.24], [120.56, 24.37],
  [120.62, 24.45], [120.68, 24.54], [120.76, 24.62], [120.84, 24.7], [120.9, 24.8], [120.96, 24.88],
  [121.02, 24.96], [121.08, 25.04], [121.16, 25.09], [121.26, 25.12], [121.35, 25.15], [121.41, 25.18],
  [121.46, 25.25],
];
const PENGHU = [
  [119.52, 23.67], [119.56, 23.72], [119.62, 23.7], [119.68, 23.66], [119.7, 23.58], [119.66, 23.53],
  [119.6, 23.54], [119.56, 23.56], [119.54, 23.62],
];
const KINMEN = [
  [118.24, 24.45], [118.28, 24.5], [118.34, 24.51], [118.41, 24.5], [118.47, 24.48], [118.45, 24.43],
  [118.39, 24.41], [118.33, 24.42], [118.28, 24.42],
];
const MATSU = [
  [119.9, 26.16], [119.92, 26.17], [119.95, 26.165], [119.96, 26.15], [119.94, 26.14], [119.91, 26.145],
];

const pathOf = (pts, frame) => 'M' + pts.map(([lng, lat]) => project(lng, lat, frame).map((v) => v.toFixed(1)).join(',')).join('L') + 'Z';

function el(name, attrs = {}, parent) {
  const n = document.createElementNS(NS, name);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  if (parent) parent.appendChild(n);
  return n;
}

function drawBase(svg) {
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  svg.innerHTML = '';
  const land = el('g', { class: 'land' }, svg);
  el('path', { d: pathOf(TAIWAN, MAIN) }, land);
  el('path', { d: pathOf(PENGHU, MAIN) }, land);
  for (const [key, f] of Object.entries(INSETS)) {
    const g = el('g', { class: 'inset' }, svg);
    el('rect', { x: f.x0 - 4, y: f.y0 - 4, width: f.w + 8, height: f.h + 8, rx: 6 }, g);
    el('path', { d: pathOf(key === 'kinmen' ? KINMEN : MATSU, f), class: 'island' }, g);
    const t = el('text', { x: f.x0, y: f.y0 + f.h + 2, class: 'insetlbl' }, g);
    t.textContent = f.label;
  }
  el('g', { class: 'leaders' }, svg);
  el('g', { class: 'dots' }, svg);
}

/* ---------- 圓點：大小、顏色、避免重疊 ---------- */

const R_MIN = 3.5;
const R_MAX = 17;

function radiusFn(stations) {
  // 比例尺上限至少是「每天 2 次」：冷門照類全台一個月只釋位幾次時，才不會把 1 次畫成最大的圓
  const max = Math.max(2, ...stations.map((s) => s.perDay));
  // 面積正比於每天釋位次數；0 次的站也畫一個小點，才找得到
  return (perDay) => R_MIN + (R_MAX - R_MIN) * Math.sqrt(perDay / max);
}

function tone(s) {
  const v = s.openAfter1h;
  if (v === null || v === undefined) return 'qn';
  return v < 0.2 ? 'q0' : v < 0.5 ? 'q1' : 'q2';
}

/**
 * 台北、高雄幾站相距不到 5 公里，圓點會疊在一起。簡單的鬆弛法：重疊就沿連線互推，
 * 再把每點往原位拉回一點，反覆幾十次。被推開的點畫一條細線連回實際位置。
 */
function relax(nodes, iterations = 120) {
  for (let it = 0; it < iterations; it++) {
    for (let i = 0; i < nodes.length; i++) {
      for (let j = i + 1; j < nodes.length; j++) {
        const a = nodes[i];
        const b = nodes[j];
        if (a.frame !== b.frame) continue;
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        let d = Math.hypot(dx, dy);
        const min = a.r + b.r + 1.5;
        if (d >= min) continue;
        if (d < 0.01) { dx = 0.5 - (i % 2); dy = 0.5; d = Math.hypot(dx, dy); }
        const push = (min - d) / 2;
        const ux = dx / d;
        const uy = dy / d;
        a.x -= ux * push; a.y -= uy * push;
        b.x += ux * push; b.y += uy * push;
      }
    }
    for (const n of nodes) {
      n.x += (n.x0 - n.x) * 0.04;
      n.y += (n.y0 - n.y) * 0.04;
    }
  }
}

function drawDots(svg) {
  const dots = svg.querySelector('.dots');
  const leaders = svg.querySelector('.leaders');
  dots.innerHTML = '';
  leaders.innerHTML = '';
  const r = radiusFn(data.stations);
  const nodes = data.stations.map((s) => {
    const frame = insetOf(s) ?? MAIN;
    const [x, y] = project(s.lng, s.lat, frame);
    return { s, frame, x, y, x0: x, y0: y, r: r(s.perDay) };
  });
  relax(nodes);
  // 大的先畫、小的後畫，小點不會被蓋住
  nodes.sort((a, b) => b.r - a.r);
  for (const n of nodes) {
    if (Math.hypot(n.x - n.x0, n.y - n.y0) > 2) {
      el('line', { x1: n.x0.toFixed(1), y1: n.y0.toFixed(1), x2: n.x.toFixed(1), y2: n.y.toFixed(1) }, leaders);
      el('circle', { cx: n.x0.toFixed(1), cy: n.y0.toFixed(1), r: 1.4, class: 'anchor' }, leaders);
    }
    const s = n.s;
    const g = el('g', {
      class: `stn ${tone(s)}${s.lowData ? ' low' : ''}${s.usuallyOpen ? ' open' : ''}${selected === s.dmvNo ? ' sel' : ''}`,
      tabindex: '0',
      role: 'button',
      'data-no': s.dmvNo,
      'aria-label': `${s.name}：每天釋位 ${s.perDay} 次，1 小時後仍有位 ${pct(s.openAfter1h)}${s.usuallyOpen ? '，平常就有空位' : ''}${s.lowData ? '，資料少' : ''}`,
    }, dots);
    if (s.usuallyOpen) el('circle', { cx: n.x.toFixed(1), cy: n.y.toFixed(1), r: (n.r + 3.5).toFixed(1), class: 'openring' }, g);
    el('circle', { cx: n.x.toFixed(1), cy: n.y.toFixed(1), r: n.r.toFixed(1), class: 'dot' }, g);
    // 觸控用的隱形大圈：手指點得到小站
    el('circle', { cx: n.x.toFixed(1), cy: n.y.toFixed(1), r: Math.max(n.r, 11).toFixed(1), class: 'hit' }, g);
    const tip = el('title', {}, g);
    tip.textContent = s.name;
  }
}

/* ---------- 摘要卡 ---------- */

function renderDetail() {
  const box = $('#detail');
  const s = data?.stations.find((x) => x.dmvNo === selected);
  if (!s) {
    box.innerHTML = '<p class="hint">點地圖上的圓點，或下方表格的站名，看這一站的摘要。</p>';
    return;
  }
  const scanMin = Math.round(data.scanMinutes);
  const cold = s.samples > 0 && s.openAfter1h === null;
  const lines = [];
  lines.push(
    s.released
      ? `最近 ${data.days} 天釋位 <b>${s.released}</b> 次，平均每天 <b>${s.perDay}</b> 次。`
      : `最近 ${data.days} 天沒有偵測到釋位。`,
  );
  if (hasPeak(s)) {
    lines.push(`最常在 <b>${hourLabel(s.peakHour)}</b>釋出（占 ${pct(s.peakHourShare)}）。`);
  } else if (s.released) {
    lines.push('釋位時段分散，沒有特別集中的時間。');
  }
  if (cold) {
    lines.push(`這個照類約 ${scanMin} 分鐘才掃一次，量不出名額撐多久。`);
  } else if (s.samples) {
    lines.push(
      `名額釋出後 <b>10 分鐘</b>還有位的比例 <b>${pct(s.openAfter10m)}</b>，<b>1 小時</b>後 <b>${pct(s.openAfter1h)}</b>` +
        (s.medianFillMinutes !== null ? `；被搶光的那些，中位數約 ${Math.round(s.medianFillMinutes)} 分鐘。` : '。'),
    );
  }
  const verdict =
    s.usuallyOpen ? ['good', '平常就有空位，不太需要搶。']
    : tone(s) === 'q0' ? ['bad', '名額一放出來很快就沒了，看到通知要馬上報名。']
    : tone(s) === 'q1' ? ['warn', '名額通常撐不到一小時，看到通知盡快報名。']
    : tone(s) === 'q2' ? ['ok', '釋出的名額多半能撐超過一小時。']
    : null;
  const openSlots = s.futureSlots - s.fullSlots;
  box.innerHTML = `
    <div class="dhead">
      <h2>${esc(s.name)}</h2>
      <span class="count">${esc(s.county)}</span>
      <button type="button" class="ghost icon dclose" aria-label="關閉摘要"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg></button>
    </div>
    ${verdict ? `<p class="verdict ${verdict[0]}">${verdict[1]}</p>` : ''}
    <ul class="dlist">${lines.map((l) => `<li>${l}</li>`).join('')}
      <li>今天起 <b>${s.futureSlots}</b> 場，${s.futureSlots ? `其中 <b>${s.fullSlots}</b> 場額滿、${openSlots} 場還有位。` : '目前沒有開放的場次。'}</li>
    </ul>
    ${s.lowData ? `<p class="mini warn">資料少：30 天內能追蹤的釋位只有 ${s.samples} 次（少於 ${data.minSamples}），比例僅供參考。</p>` : `<p class="mini">依 ${s.samples} 次釋位計算。</p>`}
    <a class="primary dgo" href="/station/${encodeURIComponent(s.dmvNo)}?type=${encodeURIComponent(data.licenseType)}">看這一站的場次與釋位時段 →</a>`;
  box.querySelector('.dclose').addEventListener('click', () => select(null));
}

/* ---------- 表格 ---------- */

function sortValue(s, k) {
  if (k === 'name') return s.dmvNo;
  if (k === 'peakHour') return hasPeak(s) ? s.peakHour : null;
  if (k === 'fullShare') return s.futureSlots ? s.fullSlots / s.futureSlots : null;
  return s[k];
}

function renderTable() {
  const rows = [...data.stations].sort((a, b) => {
    const va = sortValue(a, sortKey);
    const vb = sortValue(b, sortKey);
    // 沒有值的永遠排最後
    if (va === null || va === undefined) return 1;
    if (vb === null || vb === undefined) return -1;
    return (va < vb ? -1 : va > vb ? 1 : 0) * sortDir || a.dmvNo.localeCompare(b.dmvNo);
  });
  for (const th of document.querySelectorAll('#tbl th')) {
    th.setAttribute('aria-sort', th.dataset.k === sortKey ? (sortDir > 0 ? 'ascending' : 'descending') : 'none');
  }
  $('#tbl tbody').innerHTML = rows
    .map((s) => {
      const tags = [
        s.usuallyOpen ? '<span class="tag wk">平常有位</span>' : '',
        s.lowData ? '<span class="tag">資料少</span>' : '',
      ].join('');
      return `<tr data-no="${esc(s.dmvNo)}" class="${selected === s.dmvNo ? 'sel' : ''}">
        <td><button type="button" class="stbtn"><i class="sw ${tone(s)}${s.lowData ? ' low' : ''}" aria-hidden="true"></i>${esc(s.name)}</button>${tags}</td>
        <td class="num">${s.perDay}</td>
        <td class="num">${pct(s.openAfter10m)}</td>
        <td class="num ${tone(s)}t">${pct(s.openAfter1h)}</td>
        <td class="num">${hasPeak(s) ? hourLabel(s.peakHour) : s.released ? '<span class="mini">分散</span>' : '—'}</td>
        <td class="num">${s.futureSlots ? `${s.fullSlots}/${s.futureSlots}` : '—'}</td>
      </tr>`;
    })
    .join('');
}

/* ---------- 照類切換與整體 ---------- */

function renderChips() {
  $('#typeChips').innerHTML = data.licenseTypes
    .map((t) => `<button type="button" class="chip${t.code === activeType ? ' on' : ''}" data-type="${esc(t.code)}" aria-pressed="${t.code === activeType}">${esc(shortType(t))}</button>`)
    .join('');
}

function renderSummary() {
  const st = data.stations;
  const total = st.reduce((n, s) => n + s.released, 0);
  const t = data.licenseTypes.find((x) => x.code === data.licenseType);
  const fast = st.filter((s) => !s.lowData && tone(s) === 'q0').length;
  const open = st.filter((s) => s.usuallyOpen).length;
  $('#mapCount').textContent = `${shortType(t)} · 30 天共釋位 ${total.toLocaleString()} 次`;
  $('#lede').innerHTML =
    `最近 ${data.days} 天，<b>${esc(shortType(t))}</b>全台共偵測到 ${total.toLocaleString()} 次釋位。` +
    (fast ? `有 ${fast} 站的名額通常不到一小時就被搶光；` : '') +
    `${open} 站平常就有空位。`;
  const scanMin = Math.round(data.scanMinutes);
  $('#scanNote').textContent =
    data.scanMinutes > 10
      ? `這個照類約每 ${scanMin} 分鐘才掃一次，量不到「10 分鐘」「1 小時」後的變化，地圖只看得出多常釋位。`
      : `這個照類約每 ${scanMin} 分鐘掃一次，所以「10 分鐘後」其實是「下一次掃描時」，時間只能精確到這個尺度。`;
  $('#minSamples').textContent = data.minSamples;
  $('#apiLink').href = `/api/release-map?licenseType=${encodeURIComponent(data.licenseType)}`;
  const at = new Date(data.at);
  const pill = $('#asOf');
  pill.className = 'pill';
  pill.querySelector('.t').textContent = `統計於 ${at.toLocaleTimeString('zh-TW', { hour: '2-digit', minute: '2-digit', hour12: false })}`;
  pill.title = `統計時間：${at.toLocaleString('zh-TW', { hour12: false })}（每 ${Math.round(data.cacheSeconds / 60)} 分鐘重算）`;
}

function renderAll() {
  renderChips();
  renderSummary();
  drawDots($('#map'));
  renderTable();
  renderDetail();
}

function select(no) {
  selected = no;
  for (const g of document.querySelectorAll('#map .stn')) g.classList.toggle('sel', g.dataset.no === no);
  for (const tr of document.querySelectorAll('#tbl tbody tr')) tr.classList.toggle('sel', tr.dataset.no === no);
  renderDetail();
  // 手機上摘要卡在地圖下面，捲過去才看得到
  if (no && matchMedia('(max-width: 960px)').matches) $('#detail').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

async function load() {
  const seq = ++loadSeq;
  $('#map').classList.add('loading');
  try {
    const res = await fetch(`/api/release-map?licenseType=${encodeURIComponent(activeType)}`);
    const body = await res.json();
    if (!res.ok) throw new Error(body.error || `HTTP ${res.status}`);
    if (seq !== loadSeq) return;
    data = body;
    renderAll();
  } catch (e) {
    if (seq !== loadSeq) return;
    $('#asOf').className = 'pill stale';
    $('#asOf .t').textContent = '載入失敗';
    $('#tbl tbody').innerHTML = `<tr><td colspan="6" class="empty">載入失敗：${esc(e.message)}</td></tr>`;
  } finally {
    if (seq === loadSeq) $('#map').classList.remove('loading');
  }
}

/* ---------- 事件 ---------- */

drawBase($('#map'));

$('#typeChips').addEventListener('click', (e) => {
  const b = e.target.closest('[data-type]');
  if (!b || b.dataset.type === activeType) return;
  activeType = b.dataset.type;
  const u = new URL(location.href);
  if (activeType === DEFAULT_TYPE) u.searchParams.delete('type');
  else u.searchParams.set('type', activeType);
  history.replaceState(null, '', u);
  for (const c of document.querySelectorAll('#typeChips .chip')) {
    c.classList.toggle('on', c.dataset.type === activeType);
    c.setAttribute('aria-pressed', String(c.dataset.type === activeType));
  }
  load();
});

$('#map').addEventListener('click', (e) => {
  const g = e.target.closest('.stn');
  select(g ? g.dataset.no : null);
});
$('#map').addEventListener('keydown', (e) => {
  const g = e.target.closest('.stn');
  if (g && (e.key === 'Enter' || e.key === ' ')) {
    e.preventDefault();
    select(g.dataset.no);
  }
});

$('#tbl thead').addEventListener('click', (e) => {
  const th = e.target.closest('th[data-k]');
  if (!th || !data) return;
  if (sortKey === th.dataset.k) sortDir = -sortDir;
  else { sortKey = th.dataset.k; sortDir = sortKey === 'name' || sortKey === 'openAfter10m' || sortKey === 'openAfter1h' || sortKey === 'peakHour' ? 1 : -1; }
  renderTable();
});
$('#tbl tbody').addEventListener('click', (e) => {
  const tr = e.target.closest('tr[data-no]');
  if (tr) select(tr.dataset.no);
});

$('#share').addEventListener('click', async () => {
  const btn = $('#share');
  try {
    await navigator.clipboard.writeText(location.href);
    btn.classList.add('done');
    btn.querySelector('.lbl').textContent = '已複製';
    setTimeout(() => { btn.classList.remove('done'); btn.querySelector('.lbl').textContent = '複製連結'; }, 1600);
  } catch { /* 不支援剪貼簿就算了 */ }
});

load();
(window.requestIdleCallback ?? ((fn) => setTimeout(fn, 200)))(() => import('/aura.js').then((m) => m.initAura()).catch(() => {}));
