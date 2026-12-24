// 出國神器 — 世界地圖主視覺
const $ = (s) => document.querySelector(s);
const fmt = (n) => "NT$" + Math.round(n).toLocaleString("zh-TW");
const md = (s) => (s ? s.slice(5).replace("-", "/") : "");
const ago = (iso) => {
  if (!iso) return "—";
  const m = Math.round((Date.now() - new Date(iso)) / 60000);
  if (m < 1) return "剛剛";
  if (m < 60) return `${m} 分鐘前`;
  if (m < 1440) return `${Math.round(m / 60)} 小時前`;
  return `${Math.round(m / 1440)} 天前`;
};
const until = (iso) => {
  if (!iso) return "—";
  const m = Math.round((new Date(iso) - Date.now()) / 60000);
  if (m <= 0) return "即將";
  if (m < 60) return `${m} 分鐘後`;
  return `${Math.floor(m / 60)} 小時 ${m % 60} 分後`;
};

const hm = (iso) => (iso ? iso.slice(11, 16) : "");
const mdhm = (iso) => (iso ? `${md(iso.slice(0, 10))} ${hm(iso)}` : "—");
// 拿掉轉機與時段篩選，只保留機場與日期
const unfiltered = (url) => {
  const u = new URL(url);
  u.searchParams.delete("stops");
  u.searchParams.delete("departure-times");
  return u.toString();
};
const comboTag = (d) => (d.kind === "combo" ? `<span class="combo-tag">單程組合</span>` : "");
const nightsTxt = (d) => (d.nights != null ? `${d.nights + 1} 天 ${d.nights} 夜` : "");

let S = null;            // 最新狀態
let focused = null;      // 目前選取的目的地代碼
let zoomK = 1;
let seenAlertIds = null; // 用來偵測新通知

// ---------------------------------------------------------------- 地圖 ----
const svg = d3.select("#map");
const root = svg.append("g");
const gBase = root.append("g");
const gArcs = root.append("g");
const gDots = root.append("g");
const gDeals = root.append("g");
const gOrigin = root.append("g");
const projection = d3.geoNaturalEarth1().rotate([-150, 0]);
const path = d3.geoPath(projection);
let land = null;

function sizeMap() {
  const w = innerWidth, h = innerHeight;
  svg.attr("viewBox", `0 0 ${w} ${h}`);
  // 讓地圖主體避開右側面板
  projection.fitExtent([[20, 20], [w - 400, h - 20]], { type: "Sphere" });
}

function drawBase() {
  gBase.selectAll("*").remove();
  gBase.append("path").datum({ type: "Sphere" }).attr("class", "sphere").attr("d", path);
  gBase.append("path").datum(d3.geoGraticule10()).attr("class", "graticule").attr("d", path);
  if (land) gBase.append("path").datum(land).attr("class", "land").attr("d", path);
}

const zoom = d3.zoom().scaleExtent([1, 10]).on("zoom", (e) => {
  root.attr("transform", e.transform);
  zoomK = e.transform.k;
  rescale();
});
svg.call(zoom).on("dblclick.zoom", null);
svg.on("click", (e) => { if (e.target.tagName === "path" || e.target.tagName === "svg") setFocus(null); });

function rescale() {
  const k = zoomK;
  gDots.selectAll("circle").attr("r", (d) => d.r / k).attr("stroke-width", 1 / k);
  gDeals.selectAll(".deal-dot").attr("r", 5 / k);
  gDeals.selectAll(".pulse").attr("r", 5 / k).attr("stroke-width", 1.5 / k);
  gDeals.selectAll(".deal-label").attr("font-size", 11 / k).attr("stroke-width", 3 / k)
    .attr("dx", 8 / k).attr("dy", 4 / k);
  gArcs.selectAll(".arc").attr("stroke-width", 1.4 / k);
  gOrigin.selectAll(".origin-dot").attr("r", 5 / k);
  gOrigin.selectAll(".origin-ring").attr("r", 10 / k).attr("stroke-width", 1 / k);
}

function arcPath(o, d) {
  return path({ type: "LineString", coordinates: [[o.lon, o.lat], [d.lon, d.lat]] });
}

function drawData() {
  if (!S) return;
  const o = S.origin;
  const dests = S.destinations.filter((d) => d.lat != null);
  const normal = dests.filter((d) => !d.is_deal);
  const deals = dests.filter((d) => d.is_deal);

  const prices = dests.map((d) => d.price).sort(d3.ascending);
  const lo = d3.quantile(prices, 0.05) || 0, hi = d3.quantile(prices, 0.95) || 1;
  const color = d3.scaleLinear().domain([lo, (lo + hi) / 2, hi]).range(["#4fd1c5", "#7aa2f7", "#6b7a99"]).clamp(true);
  $("#lg-min").textContent = fmt(lo);
  $("#lg-max").textContent = fmt(hi);

  normal.forEach((d) => (d.r = 3.5));
  gDots.selectAll("circle").data(normal, (d) => d.code).join("circle")
    .attr("class", (d) => "dest" + (d.code === focused ? " focus" : ""))
    .attr("cx", (d) => projection([d.lon, d.lat])[0])
    .attr("cy", (d) => projection([d.lon, d.lat])[1])
    .attr("fill", (d) => color(d.price))
    .on("mousemove", showTip).on("mouseleave", hideTip)
    .on("click", (e, d) => { e.stopPropagation(); setFocus(d.code); });

  // 特價：飛行航線 + 脈衝光圈
  const arcs = deals.slice();
  const f = dests.find((d) => d.code === focused);
  if (f && !f.is_deal) arcs.push({ ...f, _focusArc: true });
  gArcs.selectAll("path").data(arcs, (d) => d.code + !!d._focusArc).join("path")
    .attr("class", (d) => "arc" + (d._focusArc || d.code === focused ? " focus-arc" : ""))
    .attr("d", (d) => arcPath(o, d));

  const g = gDeals.selectAll("g.deal").data(deals, (d) => d.code).join((enter) => {
    const g = enter.append("g").attr("class", "deal dest");
    g.append("circle").attr("class", "pulse");
    g.append("circle").attr("class", "pulse p2");
    g.append("circle").attr("class", "deal-dot");
    g.append("text").attr("class", "deal-label");
    return g;
  });
  g.attr("transform", (d) => `translate(${projection([d.lon, d.lat])})`)
    .classed("focus", (d) => d.code === focused)
    .on("mousemove", showTip).on("mouseleave", hideTip)
    .on("click", (e, d) => { e.stopPropagation(); setFocus(d.code); });
  g.select("text").text((d) => `${d.name} ${fmt(d.price)}`);

  const op = projection([o.lon, o.lat]);
  gOrigin.selectAll("*").remove();
  gOrigin.append("circle").attr("class", "origin-ring").attr("cx", op[0]).attr("cy", op[1]);
  gOrigin.append("circle").attr("class", "origin-dot").attr("cx", op[0]).attr("cy", op[1]);

  root.classed("dim", !!focused);
  rescale();
}

const tip = $("#tooltip");
function showTip(e, d) {
  tip.hidden = false;
  tip.innerHTML = `<b>${d.name}</b> <span style="color:var(--muted)">${d.country}・${d.code}</span><br>
    ${d.kind === "combo" ? "單程組合" : "來回"} <b>${fmt(d.price)}</b>${d.discount != null ? `　<span class="${d.is_deal ? "deal-tag" : ""}">比均價${d.discount >= 0 ? "低" : "高"} ${Math.abs(d.discount)}%</span>` : ""}<br>
    <span style="color:var(--muted)">${md(d.depart_date)} 出發${d.return_date ? ` → ${md(d.return_date)} 回程` : ""}　${nightsTxt(d)}</span>`;
  const x = Math.min(e.clientX + 14, innerWidth - tip.offsetWidth - 10);
  tip.style.left = x + "px";
  tip.style.top = e.clientY + 14 + "px";
}
function hideTip() { tip.hidden = true; }

// --------------------------------------------------------------- 側欄 ----
function itemHTML(d) {
  const off = d.discount != null && d.discount > 0 ? `-${d.discount}%` : "";
  return `<div class="item ${d.is_deal ? "deal" : ""} ${d.code === focused ? "focus" : ""}" data-code="${d.code}">
    <div class="name">${d.name}<small>${d.country}</small>${comboTag(d)}</div>
    <div class="price">${fmt(d.price)}</div>
    <div class="meta">${md(d.depart_date)}${d.return_date ? " – " + md(d.return_date) : ""}・${nightsTxt(d)}・${d.transfers === 0 ? "直飛" : d.transfers != null ? d.transfers + " 轉" : ""}</div>
    <div class="off">${off}</div></div>`;
}

function renderPanel() {
  const deals = S.destinations.filter((d) => d.is_deal);
  $("#deal-count").textContent = deals.length;
  const recent = S.alerts.slice(0, 15);
  $("#tab-deals").innerHTML = deals.length
    ? `<div class="section-title">目前特價（${deals.length}）</div>` + deals.map(itemHTML).join("") +
      (recent.length ? `<div class="section-title">通知紀錄</div>` + recent.map((a) =>
        `<div class="item" data-code="${a.dest}"><div class="name">${a.name}</div><div class="price">${fmt(a.price)}</div>
         <div class="meta">${ago(a.created_at)}・${a.reason}</div><div></div></div>`).join("") : "")
    : `<div class="empty">目前沒有特別便宜的機票。<br>程式會持續在背景掃描，<br>一出現特價就會通知你。</div>`;
  renderAll();
}

function renderAll() {
  const q = $("#search").value.trim().toLowerCase();
  const list = S.destinations.filter((d) => !q ||
    [d.name, d.name_en, d.country, d.code].join(" ").toLowerCase().includes(q));
  $("#all-list").innerHTML = list.map(itemHTML).join("") || `<div class="empty">找不到符合的目的地</div>`;
}
$("#search").addEventListener("input", renderAll);

$("#panel").addEventListener("click", (e) => {
  const it = e.target.closest(".item");
  if (it) setFocus(it.dataset.code, true);
});
document.querySelectorAll("#panel nav button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("#panel nav button").forEach((x) => x.classList.toggle("active", x === b));
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.id === "tab-" + b.dataset.tab));
}));

// ------------------------------------------------------------- 詳細卡 ----
async function setFocus(code, fly) {
  focused = code;
  drawData();
  document.querySelectorAll(".item").forEach((el) => el.classList.toggle("focus", el.dataset.code === code));
  const box = $("#detail");
  const d = code && S.destinations.find((x) => x.code === code);
  if (!d) { box.hidden = true; return; }
  if (fly && d.lat != null) {
    const [x, y] = projection([d.lon, d.lat]);
    const k = Math.max(zoomK, 2.2);
    svg.transition().duration(800).call(zoom.transform,
      d3.zoomIdentity.translate((innerWidth - 380) / 2 - x * k, innerHeight / 2.4 - y * k).scale(k));
  }
  box.hidden = false;
  box.innerHTML = `<button class="close">✕</button>
    <h2>${d.name}<small>${d.country}・${d.code}</small></h2>
    <div class="big ${d.is_deal ? "deal" : ""}">${fmt(d.price)} <span style="font-size:13px;color:var(--muted);font-weight:400">${d.kind === "combo" ? "去回程單程合計" : "來回"}</span> ${comboTag(d)}</div>
    ${d.reasons.map((r) => `<div class="reason">🔥 ${r}</div>`).join("")}
    <div class="facts">
      <div>去程起飛（臺北）<b>${d.depart_at ? mdhm(d.depart_at) : d.depart_date}</b></div>
      <div>抵達（當地）<b>${mdhm(d.arrive_at)}</b></div>
      <div>停留<b>${nightsTxt(d) || "—"}</b></div>
      <div>回程起飛（當地）<b>${d.return_at ? mdhm(d.return_at) : d.return_date || "—"}</b></div>
      <div>航空<b>${d.airline || "—"}</b></div>
      <div>轉機<b>${d.transfers === 0 ? "直飛" : (d.transfers ?? "?") + " 轉"}</b></div>
    </div>
    <svg id="spark"></svg>
    <div class="spark-cap"><span>近 60 天最低價走勢</span><span>${d.baseline ? "虛線 = 均價 " + fmt(d.baseline) : "歷史資料累積中"}</span></div>
    ${d.kind === "combo"
      ? `<div class="combo-note">去程與回程是兩張獨立的單程票，需分開訂購。若去程延誤導致錯過回程，航空公司不負責。</div>
         <a class="book" href="${d.link}" target="_blank" rel="noopener">Skyscanner 去程 →</a>
         <a class="book secondary" href="${d.link_back}" target="_blank" rel="noopener">Skyscanner 回程 →</a>`
      : `<a class="book" href="${d.link}" target="_blank" rel="noopener">在 Skyscanner 查看並訂票 →</a>`}
    <div class="link-note">已預先篩選日期、機場、轉機與起飛時段；Skyscanner 為即時報價，價格可能與此處不同。
      若顯示查無結果，可改用不篩選的搜尋：<a href="${unfiltered(d.link)}" target="_blank" rel="noopener">${d.kind === "combo" ? "去程" : "來回"}</a>${d.link_back ? `・<a href="${unfiltered(d.link_back)}" target="_blank" rel="noopener">回程</a>` : ""}</div>`;
  box.querySelector(".close").onclick = () => setFocus(null);
  const hist = await fetch(`/api/history?dest=${code}`).then((r) => r.json());
  drawSpark(hist, d.baseline);
}

function drawSpark(hist, baseline) {
  const el = d3.select("#spark");
  if (el.empty() || hist.length < 2) return;
  const w = el.node().clientWidth, h = 70;
  const x = d3.scaleTime().domain(d3.extent(hist, (p) => new Date(p.t))).range([4, w - 6]);
  const vals = hist.map((p) => p.p).concat(baseline ? [baseline] : []);
  const y = d3.scaleLinear().domain(d3.extent(vals)).nice().range([h - 6, 6]);
  el.append("path").attr("class", "spark-line")
    .attr("d", d3.line().x((p) => x(new Date(p.t))).y((p) => y(p.p)).curve(d3.curveMonotoneX)(hist));
  if (baseline) el.append("line").attr("class", "spark-base").attr("x1", 0).attr("x2", w).attr("y1", y(baseline)).attr("y2", y(baseline));
  const last = hist[hist.length - 1];
  el.append("circle").attr("class", "spark-last").attr("r", 4).attr("cx", x(new Date(last.t))).attr("cy", y(last.p));
}

// ---------------------------------------------------------------- 設定 ----
const form = $("#settings");
function fillSettings() {
  const c = S.config;
  for (const k of ["scan_interval_hours", "window_days", "drop_pct", "baseline_days", "min_nights",
    "max_nights", "min_nights_longhaul", "longhaul_hours", "latest_arrival", "earliest_return"]) form[k].value = c[k] ?? "";
  form.global_max_price.value = c.global_max_price ?? "";
  form.thresholds.value = Object.entries(c.thresholds || {}).map(([k, v]) => `${k} ${v}`).join("\n");
  form.notify.checked = c.notify !== false;
  $("#token-hint").textContent = c.token_set ? "✓ 已設定 Token（留空表示不變更）" : "";
}
form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const th = {};
  form.thresholds.value.split("\n").forEach((l) => {
    const [k, v] = l.trim().split(/\s+/);
    if (k && +v) th[k.toUpperCase()] = +v;
  });
  const body = {
    scan_interval_hours: +form.scan_interval_hours.value, window_days: +form.window_days.value,
    drop_pct: +form.drop_pct.value, baseline_days: +form.baseline_days.value,
    global_max_price: form.global_max_price.value ? +form.global_max_price.value : null,
    thresholds: th, notify: form.notify.checked,
    min_nights: +form.min_nights.value, max_nights: +form.max_nights.value,
    min_nights_longhaul: +form.min_nights_longhaul.value, longhaul_hours: +form.longhaul_hours.value,
    latest_arrival: form.latest_arrival.value, earliest_return: form.earliest_return.value,
  };
  const tok = form.token.value.trim();
  if (tok) body.token = tok;
  await fetch("/api/config", { method: "POST", body: JSON.stringify(body) });
  form.token.value = "";
  toast("設定已儲存，重新掃描中…");
  scanNow();
});
$("#test-notify").onclick = () => fetch("/api/test-notify", { method: "POST" });

// ------------------------------------------------------------ 掃描/輪詢 ----
async function scanNow() {
  $("#scan-now").disabled = true;
  await fetch("/api/scan", { method: "POST" });
  setTimeout(refresh, 1500);
}
$("#scan-now").onclick = scanNow;

function toast(html, code) {
  const t = document.createElement("div");
  t.className = "toast";
  t.innerHTML = html;
  if (code) t.onclick = () => setFocus(code, true);
  $("#toasts").appendChild(t);
  setTimeout(() => t.remove(), 9000);
}

async function refresh() {
  S = await fetch("/api/state").then((r) => r.json());
  $("#mock-badge").hidden = !S.mock;
  const ls = S.last_scan;
  $("#status").innerHTML = S.scanning ? "掃描中…" :
    `${S.origin.name} 出發・${S.destinations.length} 個目的地・更新於 ${ago(S.data_time)}・下次 ${until(S.next_scan_at)}` +
    (ls && !ls.ok ? `<br><span style="color:var(--deal)">上次掃描失敗：${ls.message}</span>` : "");
  $("#scan-now").disabled = S.scanning;
  if (S.scanning) setTimeout(refresh, 2000);

  // 新通知 → 網頁上也彈出提示
  const ids = new Set(S.alerts.map((a) => a.id));
  if (seenAlertIds) S.alerts.filter((a) => !seenAlertIds.has(a.id)).slice(0, 4)
    .forEach((a) => toast(`✈️ <b>${a.name} ${fmt(a.price)}</b><br>${a.reason}`, a.dest));
  seenAlertIds = ids;

  drawData();
  renderPanel();
  if (!form.contains(document.activeElement)) fillSettings();
}

// ---------------------------------------------------------------- 啟動 ----
(async function init() {
  sizeMap();
  drawBase();
  const world = await fetch("https://cdn.jsdelivr.net/npm/world-atlas@2/countries-110m.json").then((r) => r.json());
  land = topojson.feature(world, world.objects.countries);
  drawBase();
  await refresh();
  setInterval(refresh, 60000);
})();

addEventListener("resize", () => { sizeMap(); drawBase(); drawData(); });
