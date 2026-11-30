"use strict";
// 後方流跡線の画面（ローカル専用）。地図をクリックして始点を決め、/api/traj で計算し、地図とグラフに描く。
const $ = (id) => document.getElementById(id);
const pad = (n, w = 2) => String(n).padStart(w, "0");
const COLORS = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf",
  "#0b3d91", "#b35c00", "#116611", "#8b0000", "#4b2a7b", "#5a3a2a", "#a02d77", "#444444"];
const DOM_COLORS = { d01: "#1a4fd0", d02: "#d05a1a", d03: "#1a9a4a" };
const st = { opts: null, pts: [], result: null };
const tcol = (t, i) => COLORS[(t.ci != null ? t.ci : i) % COLORS.length];       // 軌跡の色（計算したときの番号で固定。一部を消しても他の色が変わらない）
let map = null, domLayer = null, ptLayer = null, resLayer = null, rainLayer = null, markLayer = null, labelLayer = null, rainSeq = 0, rainTimer = null;

const api = async (path, body) => {
  const r = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : undefined);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.status);
  return j;
};
const say = (t, cls = "") => { const m = $("msg"); m.textContent = t; m.className = cls; };
const fmtInit = (s) => `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)} ${s.slice(8)}UTC`;
const isoToJst = (iso) => { const d = new Date(iso + ":00Z"); const j = new Date(d.getTime() + 9 * 3600e3); return `${pad(j.getUTCMonth() + 1)}/${pad(j.getUTCDate())} ${pad(j.getUTCHours())}時JST`; };
const run = () => st.opts.runs.find((r) => r.key === $("run").value);

// ---------- 地図 ----------
function initMap() {
  if (!window.L) { $("map").innerHTML = "<p style='padding:12px'>地図の部品（Leaflet）を読み込めませんでした（ネットワークを確認してください）。緯度経度を入力して「この緯度経度を追加」で始点を決められます。</p>"; return; }
  map = L.map("map", { zoomControl: true }).setView([26.3, 127.9], 8);
  L.tileLayer("https://cyberjapandata.gsi.go.jp/xyz/pale/{z}/{x}/{y}.png", { maxZoom: 18, attribution: "<a href='https://maps.gsi.go.jp/development/ichiran.html' target='_blank'>国土地理院</a>" }).addTo(map);
  map.createPane("rain"); map.getPane("rain").style.zIndex = 250;           // 降水は、枠・軌跡より下、地図タイルより上
  map.getPane("rain").style.pointerEvents = "none";
  rainLayer = L.layerGroup().addTo(map);
  domLayer = L.layerGroup().addTo(map); ptLayer = L.layerGroup().addTo(map); resLayer = L.layerGroup().addTo(map); markLayer = L.layerGroup().addTo(map); labelLayer = L.layerGroup().addTo(map);
  map.on("zoomend", () => drawAltLabels(lastCur));                          // 拡大・縮小で重なり方が変わるので、間引きをやり直す
  map.on("click", (e) => { clickPoint(e.latlng.lat, e.latlng.lng); });
}
function drawDomains() {
  if (!map) return;
  domLayer.clearLayers();
  const r = run();
  for (const d of r.domains) L.polyline(d.outline, { color: DOM_COLORS[d.name] || "#888", weight: 1.5, dashArray: "5 4" }).bindTooltip(`${d.name}（${d.dx / 1000}km）`, { sticky: true }).addTo(domLayer);
  const big = r.domains[r.domains.length - 1];                 // 最も粗い領域（最後に並ぶ）
  map.fitBounds(L.latLngBounds(big.outline), { padding: [10, 10] });
}
function drawPoints() {
  if (map) {
    ptLayer.clearLayers();
    st.pts.forEach((p, i) => L.circleMarker([p[0], p[1]], { radius: 6, color: "#c00", fillColor: "#fff", fillOpacity: 1, weight: 2 }).bindTooltip(`${i + 1}`, { permanent: true, direction: "right", offset: [6, 0] }).addTo(ptLayer));
  }
  const box = $("pts"); box.innerHTML = "";
  st.pts.forEach((p, i) => {
    const s = document.createElement("span");
    s.textContent = `${i + 1}: ${p[0].toFixed(2)}N ${p[1].toFixed(2)}E`;
    const b = document.createElement("button"); b.textContent = "×"; b.title = "削除";
    b.onclick = () => removePoint(i);
    s.appendChild(b); box.appendChild(s);
  });
}
function addPoint(lat, lon) {
  if (st.pts.length >= 12) { say("始点は12地点までです", "err"); return; }
  st.pts.push([Math.round(lat * 1000) / 1000, Math.round(lon * 1000) / 1000]);
  $("lat").value = lat.toFixed(2); $("lon").value = lon.toFixed(2);
  drawPoints(); say("");
}

// ---------- 選択肢 ----------
function fillRun() {
  const sel = $("run");
  sel.innerHTML = st.opts.runs.map((r) => `<option value="${r.key}">${fmtInit(r.init)}　${r.label}</option>`).join("");
  fillEnd(); drawDomains(); fillVidExt();
}
function fillVidExt() {                                                   // 動画の表示範囲の選択肢（軌跡に合わせる／いまの地図の表示範囲／各計算領域の全体）
  const sel = $("vidExt");
  sel.innerHTML = '<option value="traj">範囲: 軌跡に合わせる</option><option value="map">範囲: いまの地図の表示範囲</option>' +
    run().domains.slice().reverse().map((d) => '<option value="dom:' + d.name + '">範囲: ' + d.name + ' 全体（' + d.dx / 1000 + 'km）</option>').join("");
}
function fillEnd() {
  const r = run(), sel = $("end");
  const a = new Date(r.first + ":00Z").getTime(), b = new Date(r.last + ":00Z").getTime();
  const opts = [];
  for (let t = a; t <= b; t += 3600e3) { const iso = new Date(t).toISOString().slice(0, 16); opts.push(`<option value="${iso}">${iso.replace("T", " ")}UTC（${isoToJst(iso)}）</option>`); }
  sel.innerHTML = opts.join("");
  sel.value = new Date(b).toISOString().slice(0, 16);           // 既定は最後の時刻
  const span = Math.round((b - a) / 3600e3);
  $("hours").value = Math.min(12, span || 1);
  syncSlider();
}

// ---------- 計算と表示 ----------
function body(png) {
  const zs = $("zs").value.split(",").map((s) => parseFloat(s)).filter((v) => !isNaN(v));
  if (!st.pts.length) throw new Error("始点がありません。地図をクリックするか、緯度経度を入れて「この緯度経度を追加」を押してください");
  if (!zs.length) throw new Error("終点の高度を入れてください（例: 500,1500,3000）");
  return { key: $("run").value, end: $("end").value, points: st.pts, zs, hours: +$("hours").value, png: !!png };
}
async function calc(png) {
  let b;
  try { b = body(png); } catch (e) { say(e.message, "err"); return; }
  $("btnRun").disabled = $("btnPng").disabled = true;
  say(`計算中…（${st.pts.length * b.zs.length}本。数秒〜数十秒かかります）`, "run");
  try {
    const r = await api("/api/traj", b);
    r.trajs.forEach((t, i) => { t.ci = i; });
    st.result = r; draw(r); syncSlider(); drawRain();
    say(`完了（${r.elapsed}秒）`);
    if (r.png) { $("pngLink").hidden = false; $("pngLink").href = r.png; window.open(r.png, "_blank"); st.pngName = r.png.split("/").pop().replace(/\.png$/, ""); st.pngPub = false; pngPubBtn(); }
    $("btnPng").disabled = $("btnJson").disabled = $("btnOv").disabled = false;
  } catch (e) { say(e.message, "err"); }
  $("btnRun").disabled = false; $("btnPng").disabled = !st.result;
}

function draw(r, fit = true) {
  $("results").hidden = false;
  const ok = r.trajs.filter((t) => t.rec.length);
  if (map) {
    resLayer.clearLayers();
    const all = [];
    r.trajs.forEach((t, i) => {
      if (!t.rec.length) return;
      const c = tcol(t, i), ll = t.rec.map((p) => [p.lat, p.lon]);
      all.push(...ll);
      L.polyline(ll, { color: c, weight: 3, opacity: 0.85 }).addTo(resLayer);
      t.rec.filter((p) => Math.abs(p.hours_before - Math.round(p.hours_before)) < 1e-6).forEach((p) => {       // 1時間ごとの印
        L.circleMarker([p.lat, p.lon], { radius: 3.5, color: c, fillColor: "#fff", fillOpacity: 1, weight: 1.5 })
          .bindTooltip(`${t.label}　${p.hours_before.toFixed(0)}時間前　高度 ${p.z.toFixed(0)}m　${p.p.toFixed(0)}hPa　θ ${p.theta.toFixed(1)}K　(${p.dom})`).addTo(resLayer);
      });
      L.circleMarker(ll[0], { radius: 6, color: "#000", fillColor: c, fillOpacity: 1, weight: 2 }).bindTooltip(`終点 ${t.label}`).addTo(resLayer);
    });
    if (all.length && fit) map.fitBounds(L.latLngBounds(all), { padding: [30, 30] });
  }
  chart("cz", "高度 [m]", ok, (p) => p.z);
  chart("cth", "温位 [K]", ok, (p) => p.theta);
  chart("cq", "雲水＋雨水 [g/kg]", ok, (p) => p.qc + p.qr);
  const rows = r.trajs.map((t, i) => {
    const sw = `<span class="sw" style="background:${tcol(t, i)}"></span>`;
    if (!t.rec.length) return `<tr><td>${sw}${t.label}</td><td colspan="5">${t.reason}</td></tr>`;
    const o = t.rec[t.rec.length - 1];
    return `<tr><td>${sw}${t.label}</td><td>${o.hours_before.toFixed(1)}h前</td><td>${o.lat.toFixed(2)}N ${o.lon.toFixed(2)}E</td><td>${o.z.toFixed(0)}</td><td>${o.dom}</td><td style="text-align:left">${t.reason}</td></tr>`;
  });
  $("tbl").innerHTML = `<tr><th>終点（緯度経度・高度）</th><th>さかのぼった時間</th><th>出発点</th><th>高度 [m]</th><th>領域</th><th>備考</th></tr>` + rows.join("");
}

function chart(id, ylabel, trajs, f) {
  const cv = $(id), dpr = window.devicePixelRatio || 1, W = cv.clientWidth, H = cv.clientHeight;
  cv.width = W * dpr; cv.height = H * dpr;
  const g = cv.getContext("2d"); g.scale(dpr, dpr); g.clearRect(0, 0, W, H);
  const L0 = 52, R0 = 8, T0 = 8, B0 = 22;
  const xs = trajs.flatMap((t) => t.rec.map((p) => -p.hours_before)), ys = trajs.flatMap((t) => t.rec.map(f));
  if (!xs.length) return;
  let x0 = Math.min(...xs), x1 = 0, y0 = Math.min(...ys), y1 = Math.max(...ys);
  if (y1 - y0 < 1e-9) { y0 -= 1; y1 += 1; }
  const m = (y1 - y0) * 0.06; y0 -= m; y1 += m;
  const X = (v) => L0 + (v - x0) / (x1 - x0 || 1) * (W - L0 - R0), Y = (v) => H - B0 - (v - y0) / (y1 - y0) * (H - B0 - T0);
  g.font = "11px sans-serif"; g.fillStyle = "#555"; g.strokeStyle = "#e3e6ec"; g.lineWidth = 1;
  const nice = (a, b, n) => { const s = (b - a) / n, p = Math.pow(10, Math.floor(Math.log10(s))), k = [1, 2, 5, 10].find((q) => q * p >= s) * p; const out = []; for (let v = Math.ceil(a / k) * k; v <= b; v += k) out.push(v); return out; };
  nice(y0, y1, 4).forEach((v) => { g.beginPath(); g.moveTo(L0, Y(v)); g.lineTo(W - R0, Y(v)); g.stroke(); g.textAlign = "right"; g.fillText(Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(1).replace(/\.0$/, ""), L0 - 4, Y(v) + 4); });
  nice(x0, x1, 6).forEach((v) => { g.beginPath(); g.moveTo(X(v), T0); g.lineTo(X(v), H - B0); g.stroke(); g.textAlign = "center"; g.fillText(v.toFixed(0), X(v), H - 8); });
  g.save(); g.translate(11, (H - B0) / 2 + 20); g.rotate(-Math.PI / 2); g.textAlign = "center"; g.fillText(ylabel, 0, 0); g.restore();
  g.textAlign = "right"; g.fillText("終点からの時間 [h]", W - R0 - 4, T0 + 12);
  st.result.trajs.forEach((t, i) => {
    if (!t.rec.length) return;
    g.strokeStyle = tcol(t, i); g.lineWidth = 1.8; g.beginPath();
    t.rec.forEach((p, k) => { const x = X(-p.hours_before), y = Y(f(p)); k ? g.lineTo(x, y) : g.moveTo(x, y); });
    g.stroke();
  });
}

// ---------- 初期化 ----------
async function load() {
  initMap();
  try { st.opts = await api("/api/traj_options"); } catch (e) { say("計算結果の一覧を取得できません: " + e.message + (/not found|404/.test(e.message) ? "　→ サーバーが古い可能性があります。ターミナルで bash webapp/start.sh を実行し直してください（停止は Ctrl+C）" : ""), "err"); return; }
  if (!st.opts.runs.length) { say("流跡線を計算できる WRF の結果がありません。", "err"); return; }
  fillRun(); drawRain();
}
// ---------- 地上の降水量（地図の下に重ねる）と、降水の時刻スライダー ----------
const rainTimes = () => { const d = run().domains; return d[d.length - 1].times; };     // 最も粗い領域の時刻（全時刻を含む）
const rainIso = () => rainTimes()[+$("rainT").value] || $("end").value;
function syncSlider() {                                                                  // スライダーを、終点の時刻に合わせる
  const ts = rainTimes(), sl = $("rainT");
  sl.max = Math.max(0, ts.length - 1); sl.value = Math.max(0, ts.indexOf($("end").value));
}
async function drawRain() {
  if (!map) return;
  const win = +$("rain").value, seq = ++rainSeq, iso = rainIso();
  const hb = st.result ? (new Date(st.result.end + ":00Z") - new Date(iso + ":00Z")) / 3600e3 : null;
  $("rainTime").textContent = `降水の時刻: ${iso.replace("T", " ")}UTC（${isoToJst(iso)}）` + (hb === null ? "" : hb >= 0 ? `　＝ 終点の${hb.toFixed(0)}時間前` : `　＝ 終点の${(-hb).toFixed(0)}時間後（軌跡はありません）`);
  drawMarkers();
  if (!win) { rainLayer.clearLayers(); $("rainLegend").innerHTML = ""; $("rainNote").textContent = "降水は表示しません。"; return; }
  let r;
  try { r = await api("/api/traj_rain", { key: $("run").value, end: iso, window: win }); } catch (e) { if (seq === rainSeq) $("rainNote").textContent = "降水図を作れません: " + e.message; return; }
  if (seq !== rainSeq) return;                                           // 古い要求の結果は捨てる
  rainLayer.clearLayers();                                               // 新しい画像が届いてから入れ替える（ちらつき防止）
  r.layers.forEach((l) => L.imageOverlay(l.url, l.bounds, { pane: "rain", opacity: +$("rainOp").value, interactive: false }).addTo(rainLayer));
  $("rainNote").textContent = r.layers.length ? iso.replace("T", " ") + "UTC までの" + win + "時間降水量（領域: " + r.layers.map((l) => l.dom).join("・") + "）"
    : "この時刻には、その積算時間の降水データがありません（計算の開始直後など）。時刻を遅くするか、積算時間を短くしてください。";
  $("rainLegend").innerHTML = r.layers.length ? "降水量 [mm]: " + r.legend.map((k) => '<span class="sw" style="background:' + k.color + '"></span>' + k.label).join("　") : "";
}
function drawMarkers() {                                                 // スライダーの時刻に、各空気塊がいた位置を ● で示す（高度ラベルも描き直す）
  if (!map) return;
  markLayer.clearLayers();
  const cur = [];
  if (st.result) {
    const hb = (new Date(st.result.end + ":00Z") - new Date(rainIso() + ":00Z")) / 3600e3;     // 終点から何時間前か
    if (hb >= -1e-6) st.result.trajs.forEach((t, i) => {
      if (!t.rec.length) return;
      const p = t.rec.reduce((a, b) => (Math.abs(b.hours_before - hb) < Math.abs(a.hours_before - hb) ? b : a));
      if (Math.abs(p.hours_before - hb) > 0.1) return;                    // 軌跡がそこまで届いていない（打ち切り）
      L.circleMarker([p.lat, p.lon], { radius: 8, color: "#000", fillColor: tcol(t, i), fillOpacity: 1, weight: 2 })
        .bindTooltip(`${t.label}　${hb.toFixed(0)}時間前　高度 ${p.z.toFixed(0)}m　${p.p.toFixed(0)}hPa　(${p.dom})`).addTo(markLayer);
      cur.push({ t, i, p });
    });
  }
  drawAltLabels(cur);
}

// ---------- 高度ラベル（軌跡に沿って1時間ごと。画面上で重なるものは間引く） ----------
let lastCur = [];
const altText = (z) => Math.round(z / 10) * 10 + "m";
function drawAltLabels(cur) {
  lastCur = cur;
  if (!labelLayer) return;
  labelLayer.clearLayers();
  const mode = +$("alt").value;                                          // 0=なし 1=間引く 2=全部
  if (!st.result || mode === 0) return;
  const H = 13, boxes = [];
  const add = (p, c, bold, force) => {
    const text = altText(p.z), W = text.length * (bold ? 7.4 : 6.4) + 4, pt = map.latLngToContainerPoint([p.lat, p.lon]);
    const b = [pt.x + 7, pt.y - H - 3, pt.x + 7 + W, pt.y - 3];
    if (!force && mode === 1 && boxes.some((o) => b[0] < o[2] && o[0] < b[2] && b[1] < o[3] && o[1] < b[3])) return;      // 先に置いたラベルと重なる→省く
    boxes.push(b);
    L.marker([p.lat, p.lon], { interactive: false, keyboard: false, icon: L.divIcon({ className: "altlab", iconSize: [W, H], iconAnchor: [-7, H + 3],
      html: '<span style="color:' + c + (bold ? ";font-weight:800;font-size:13px" : "") + '">' + text + "</span>" }) }).addTo(labelLayer);
  };
  cur.forEach((o) => add(o.p, tcol(o.t, o.i), true, true));              // いまの位置の高度を先に置く（必ず出す。ほかのラベルはこれを避ける）
  const curHb = cur.length ? cur[0].p.hours_before : null;
  const cands = [];
  st.result.trajs.forEach((t, i) => t.rec.forEach((p) => {
    if (Math.abs(p.hours_before - Math.round(p.hours_before)) < 1e-6 && !(curHb !== null && Math.abs(p.hours_before - curHb) < 0.02)) cands.push({ t, i, p });
  }));
  cands.sort((a, b) => a.p.hours_before - b.p.hours_before || a.i - b.i);    // 終点に近い（新しい）順に優先
  cands.forEach((o) => add(o.p, tcol(o.t, o.i), false, false));
}

// ---------- 降水の濃い所を始点にする ----------
function setEndToSlider() {                                              // 始点は、降水の時刻にその場所にいた空気塊の「終点」。終点の時刻を合わせる
  const iso = rainIso();
  if ([...$("end").options].some((o) => o.value === iso)) $("end").value = iso;
}
async function clickPoint(lat, lon) {
  const win = +$("rain").value;
  if (!win) { addPoint(lat, lon); return; }                              // 降水を出していないときは、クリックした地点をそのまま追加
  let r;
  try { r = await api("/api/traj_rain_at", { key: $("run").value, end: rainIso(), window: win, lat, lon, radius_km: $("snap").checked ? +$("snapR").value : 0 }); }
  catch (e) { addPoint(lat, lon); say("降水量を取得できませんでした（クリックした地点を追加しました）: " + e.message, "err"); return; }
  if (r.value === null) { addPoint(lat, lon); say("この時刻・積算時間の降水データが無い場所です（クリックした地点を追加しました）"); return; }
  const p = r.snap || { lat, lon };
  setEndToSlider(); addPoint(p.lat, p.lon);
  say(win + "時間降水量 " + r.value + " mm（" + r.dom + "）" + (r.snap ? " → 半径" + r.snap.radius_km + "km で最大 " + r.snap.value + " mm の地点へ寄せました" : "") + "。終点の時刻を " + rainIso().replace("T", " ") + "UTC に合わせました");
}
$("btnPeaks").onclick = async () => {
  const win = +$("rain").value;
  if (!win) { say("「地上の降水（地図）」を、1・3・6時間のいずれかにしてください", "err"); return; }
  try {
    const r = await api("/api/traj_rain_at", { key: $("run").value, end: rainIso(), window: win, mode: "peaks", n: 3, sep_km: 20 });
    if (!r.peaks || !r.peaks.length) { say("この時刻・積算時間には、降水の濃い所がありません"); return; }
    setEndToSlider();
    r.peaks.forEach((p) => addPoint(p.lat, p.lon));
    say("降水の濃い所を " + r.peaks.length + " か所追加しました（" + r.dom + "・" + win + "時間降水量: " + r.peaks.map((p) => p.value + " mm").join("、") + "）。終点の時刻を " + rainIso().replace("T", " ") + "UTC に合わせました");
  } catch (e) { say(e.message, "err"); }
};

function stepSlider(d) {
  const sl = $("rainT"), n = +sl.max + 1;
  sl.value = (+sl.value + d + n) % n;                                    // 端では反対側へ回る
  drawRain();
}
$("rain").onchange = drawRain;
$("end").addEventListener("change", () => { syncSlider(); drawRain(); });
$("rainT").oninput = drawRain;
$("rtPrev").onclick = () => stepSlider(-1);
$("rtNext").onclick = () => stepSlider(1);
$("rtPlay").onclick = () => {
  if (rainTimer) { clearInterval(rainTimer); rainTimer = null; $("rtPlay").textContent = "再生"; return; }
  $("rtPlay").textContent = "停止";
  rainTimer = setInterval(() => stepSlider(1), 1000);
};
$("rainOp").oninput = () => rainLayer && rainLayer.eachLayer((l) => l.setOpacity(+$("rainOp").value));

$("run").onchange = () => { st.result = null; $("results").hidden = true; if (resLayer) { resLayer.clearLayers(); markLayer.clearLayers(); } $("btnPng").disabled = $("btnJson").disabled = $("btnOv").disabled = true; fillEnd(); drawDomains(); drawRain(); };
$("btnAdd").onclick = () => { const la = parseFloat($("lat").value), lo = parseFloat($("lon").value); if (isNaN(la) || isNaN(lo)) { say("緯度・経度を入れてください", "err"); return; } addPoint(la, lo); };
// 結果（地図の軌跡・グラフ・表・● の印・図/JSON/通常版への重ね表示/動画のプレーヤー）を消す。始点の一覧とは別
function clearResult() {
  st.result = null; $("results").hidden = true;
  if (resLayer) { resLayer.clearLayers(); markLayer.clearLayers(); labelLayer.clearLayers(); }
  $("btnPng").disabled = $("btnJson").disabled = $("btnOv").disabled = true;
  $("pngLink").hidden = $("ovLink").hidden = $("pngPub").hidden = true;
  $("vidBox").hidden = true; $("vid").pause();
}
function removePoint(i) {                                              // 始点を1つ消す。その始点の軌跡も、結果から消す（ほかの軌跡は残す）
  const p = st.pts[i];
  st.pts.splice(i, 1);
  if (st.result) {
    st.result.trajs = st.result.trajs.filter((t) => !(Math.abs(t.lat0 - p[0]) < 1e-6 && Math.abs(t.lon0 - p[1]) < 1e-6));
    if (st.result.trajs.length) { draw(st.result, false); drawMarkers(); } else clearResult();
  }
  drawPoints();
}
$("btnClear").onclick = () => { st.pts = []; clearResult(); drawPoints(); drawRain(); say(""); };
$("btnRun").onclick = () => calc(false);
$("btnPng").onclick = () => calc(true);
$("btnJson").onclick = () => {
  if (!st.result) return;
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([JSON.stringify(st.result, null, 1)], { type: "application/json" }));
  a.download = "trajectory.json"; a.click(); URL.revokeObjectURL(a.href);
};
// ---------- 公開サイトのギャラリーに載せる（動画・図。載るのは、通常版の「公開サイトへ反映」を押したとき） ----------
function pngPubBtn() { const b = $("pngPub"); b.hidden = !st.pngName; b.textContent = st.pngPub ? "公開から外す（図）" : "この図を公開サイトに載せる"; }
// 公開リストに入れて（外して）、ギャラリーだけを公開サイトへ反映する（確認つき。画像は作り直さないので、数十秒で終わる）
const PUBLIC_GALLERY = "https://masauehr.github.io/mac_wx_lab/gallery.html";
async function publishNow(name, cur, what) {
  const on = !cur;
  if (!confirm((on ? what + "を、公開サイトのギャラリーに載せます。" : what + "を、公開サイトのギャラリーから外します。") +
      "\n\nギャラリーだけを更新します（反映に数十秒。公開サイトに表示されるまで、さらに約10分かかります）。よろしいですか？")) return null;
  await api("/api/media_publish", { name, on });
  await api("/api/publish_gallery", {});
  let retried = false;
  for (let i = 0; i < 120; i++) {                                         // 終わるまで待つ（最大2分）
    await new Promise((r) => setTimeout(r, 1000));
    const s = await api("/api/publish_status");
    if (s.status === "running") continue;
    if (s.status === "done") return { on, log: s.log };
    if (!retried && !(s.log || []).length) { retried = true; await api("/api/publish_gallery", {}); continue; }       // ログが空のまま異常終了したときは、1回だけやり直す
    throw new Error("公開に失敗しました（終了コード " + s.returncode + "）: " + (s.log || []).slice(-3).join(" / "));
  }
  throw new Error("公開の処理が終わりません（サーバーのログを確認してください）");
}
$("pngPub").onclick = async () => {
  $("pngPub").disabled = true; say("公開サイトへ反映しています…", "run");
  try {
    const r = await publishNow(st.pngName, st.pngPub, "この図");
    if (r) { st.pngPub = r.on; pngPubBtn(); say((r.on ? "図を公開サイトへ反映しました" : "図を公開サイトから外しました") + "。表示されるまで約10分かかります（ギャラリー: " + PUBLIC_GALLERY + "）。"); }
    else say("");
  } catch (e) { say(e.message, "err"); }
  $("pngPub").disabled = false;
};
$("vidPub").onclick = async () => {
  $("vidPub").disabled = true; $("vidPubMsg").textContent = "公開サイトへ反映しています…";
  try {
    const r = await publishNow(st.vidName, st.vidPub, "この動画");
    if (r) { st.vidPub = r.on; $("vidPub").textContent = r.on ? "公開から外す" : "公開サイトに載せる"; $("vidPubMsg").textContent = (r.on ? "公開サイトへ反映しました" : "公開サイトから外しました") + "。表示されるまで約10分かかります。"; }
    else $("vidPubMsg").textContent = "";
  } catch (e) { $("vidPubMsg").textContent = e.message; }
  $("vidPub").disabled = false;
};

// ---------- 動画（mp4）を作る（別プロセス。立体動画と同じ仕組みで、進み具合を /api/vol_status で見る） ----------
let vidTimer = null;
async function makeVideo() {
  let b;
  try { b = body(false); } catch (e) { say(e.message, "err"); return; }
  b.window = +$("rain").value; b.step_min = +$("vidStep").value; b.labels = +$("alt").value;
  const ev = $("vidExt").value;
  if (ev === "map" && map) { const bd = map.getBounds(); b.extent = { mode: "bounds", west: bd.getWest(), east: bd.getEast(), south: bd.getSouth(), north: bd.getNorth() }; }
  else if (ev.startsWith("dom:")) b.extent = { mode: "domain", name: ev.slice(4) };
  else b.extent = { mode: "traj" };
  try { drawVid(await api("/api/traj_video", b)); pollVid(); } catch (e) { say(e.message, "err"); }
}
function drawVid(j) {
  const run_ = j.state === "running";
  $("btnVid").disabled = run_;
  $("vidBar").hidden = !(run_ || j.state === "error" || j.state === "cancelled");
  $("vidCancel").hidden = !run_;
  const pct = j.total ? Math.round(100 * (j.progress || 0) / j.total) : 0;
  $("vbar").firstElementChild.style.width = (j.state === "done" ? 100 : pct) + "%";
  if (run_) $("vidMsg").textContent = "動画を作成中: " + j.msg + "（" + pct + "%・経過 " + j.elapsed + "秒）";
  else if (j.state === "error") $("vidMsg").textContent = j.msg;
  else if (j.state === "cancelled") $("vidMsg").textContent = "中止しました";
  else if (j.state === "done" && j.meta && j.meta.kind === "traj") {
    $("vidBox").hidden = false; $("vid").src = j.url; $("vid").play().catch(() => {});
    $("vidDl").href = j.url; $("vidDl").download = j.meta.name;
    st.vidName = j.meta.name.replace(/\.mp4$/, ""); st.vidPub = false; $("vidPub").textContent = "公開サイトに載せる"; $("vidPubMsg").textContent = "";
    say("動画ができました（" + j.took + "秒）。下のプレーヤーで再生できます。");
  }
  return j;
}
function pollVid() {
  clearTimeout(vidTimer);
  vidTimer = setTimeout(async () => {
    let j; try { j = drawVid(await api("/api/vol_status")); } catch (e) { say("動画の状態を取得できません: " + e.message, "err"); return; }
    if (j.state === "running") pollVid();
  }, 1000);
}
$("btnVid").onclick = makeVideo;
$("alt").onchange = () => drawAltLabels(lastCur);
$("vidCancel").onclick = async () => { await api("/api/vol_cancel", {}); pollVid(); };

// 通常版の降水図に重ねる: 結果をブラウザに保存（通常版が読む）。通常版の同じ図（初期時刻・モデル・降水図・終点の時刻）を開くリンクを出す
$("btnOv").onclick = () => {
  if (!st.result) return;
  const r = st.result, ru = run();
  const trajs = r.trajs.map((t, i) => ({ t, i })).filter((o) => o.t.rec.length).map((o) => ({
    label: o.t.label, color: tcol(o.t, o.i),
    pts: o.t.rec.map((p) => [+p.lat.toFixed(3), +p.lon.toFixed(3), +p.hours_before.toFixed(3), Math.round(p.z), p.dom]) }));
  try {
    localStorage.setItem("trajOverlay", JSON.stringify({ id: Date.now(), key: ru.key, label: ru.label + "（" + fmtInit(ru.init) + "）", end: r.end, hours: r.hours, trajs }));
  } catch (e) { say("ブラウザに保存できませんでした: " + e.message, "err"); return; }
  const ft = Math.round((new Date(r.end + ":00Z") - new Date(Date.UTC(+ru.init.slice(0, 4), +ru.init.slice(4, 6) - 1, +ru.init.slice(6, 8), +ru.init.slice(8)))) / 3600e3);
  const model = ru.id === "ctl" ? "wrf" : "x_" + ru.id + "_d01";
  const a = $("ovLink"); a.hidden = false;
  a.href = "./#init=" + ru.init + "&region=wrf&model=" + model + "&chart=surf_rr1&ft=" + ft;
  say("保存しました。「通常版で開く」を押すと、同じ時刻の降水図（1時間降水）に重なって開きます。通常版を既に開いているときは、すぐに反映されます。");
};
window.addEventListener("resize", () => {            // 幅が変わったら、グラフだけ描き直す（地図の位置は動かさない）
  if (!st.result) return;
  const ok = st.result.trajs.filter((t) => t.rec.length);
  chart("cz", "高度 [m]", ok, (p) => p.z); chart("cth", "温位 [K]", ok, (p) => p.theta); chart("cq", "雲水＋雨水 [g/kg]", ok, (p) => p.qc + p.qr);
});
load();
