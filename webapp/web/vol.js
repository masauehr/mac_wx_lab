"use strict";
// 立体動画の画面（ローカル専用）。設定して /api/vol_start で作り、進み具合を /api/vol_status で見て、できたら再生する。
const $ = (id) => document.getElementById(id);
const st = { opts: null, timer: null, current: null };

const api = async (path, body) => {
  const r = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : undefined);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.status);
  return j;
};
const say = (t, err) => { const m = $("msg"); m.textContent = t; m.className = err ? "err" : ""; };
const fmtInit = (s) => `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)} ${s.slice(8)}UTC`;
const isoJst = (iso) => { const j = new Date(new Date(iso + ":00Z").getTime() + 9 * 3600e3); return `${j.getUTCMonth() + 1}/${j.getUTCDate()} ${String(j.getUTCHours()).padStart(2, "0")}時JST`; };
const run = () => st.opts.runs.find((r) => r.key === $("run").value);
const dom = () => run().domains.find((d) => d.name === $("dom").value);

function fillRun() {
  $("run").innerHTML = st.opts.runs.map((r) => `<option value="${r.key}">${fmtInit(r.init)}　${r.label}</option>`).join("");
  fillDom();
}
function fillDom() {
  const r = run();
  // 細かい領域（先頭）を既定に。1コマしかない領域（遅れて開始したばかり等）は選べない
  $("dom").innerHTML = r.domains.filter((d) => d.times.length > 1).map((d) => `<option value="${d.name}">${d.name}（${d.dx / 1000}km・${d.times.length}時刻）</option>`).join("");
  fillTimes();
}
function fillTimes() {
  const d = dom(), opts = d.times.map((t, i) => `<option value="${i}">${t.replace("T", " ")}UTC（${isoJst(t)}）</option>`).join("");
  $("t0").innerHTML = opts; $("t1").innerHTML = opts;
  $("t0").value = 0; $("t1").value = d.times.length - 1;
  $("pvT").innerHTML = opts; $("pvT").value = Math.floor((d.times.length - 1) / 2);      // プレビューの時刻（既定は真ん中）
  estimate(); pvSchedule();
}
function nFrames() { return (+$("t1").value - +$("t0").value) * +$("sub").value + 1; }
function estimate() {
  const n = nFrames(), w = +$("size").value.split("x")[0];
  const sec = Math.max(1, Math.round(n * (w >= 1900 ? 1.2 : w >= 1280 ? 0.3 : 0.2)));
  $("est").textContent = n < 2 ? "終了を開始より後にしてください" : `${n}コマ（動画の長さ ${(n / +$("fps").value).toFixed(1)}秒）。作成にかかる時間は、目安で ${sec}秒〜（領域が大きいほど長い）`;
}

function body() {
  return { key: $("run").value, dom: $("dom").value, k0: +$("t0").value, k1: +$("t1").value, sub: +$("sub").value, size: $("size").value,
    exag: +$("exag").value, ztop: +$("ztop").value, th: [0, 1, 2, 3].map((i) => +$("th" + i).value), elev: +$("elev").value, az: +$("az").value, sweep: 0, fps: +$("fps").value };
}
async function start() {
  try { drawJob(await api("/api/vol_start", body())); poll(); } catch (e) { say(e.message, true); }
}
function drawJob(j) {
  const run_ = j.state === "running";
  $("btnRun").disabled = run_; $("btnCancel").disabled = !run_;
  const pct = j.total ? Math.round(100 * (j.progress || 0) / j.total) : 0;
  $("bar").firstElementChild.style.width = (j.state === "done" ? 100 : pct) + "%";
  if (j.state === "running") say(`${j.msg}（${pct}%・経過 ${j.elapsed}秒）`);
  else if (j.state === "done") { say(`完了（${j.took}秒）`); show(j.meta, j.url); loadList(); }
  else if (j.state === "error") say(j.msg, true);
  else if (j.state === "cancelled") say("中止しました");
  return j;
}
function poll() {
  clearTimeout(st.timer);
  st.timer = setTimeout(async () => {
    let j; try { j = drawJob(await api("/api/vol_status")); } catch (e) { say("状態を取得できません: " + e.message, true); return; }
    if (j.state === "running") poll();
  }, 1000);
}

function pubBtn() {                                                       // 「公開サイトに載せる」「削除」ボタンの表示
  const b = $("vPub");
  b.hidden = !st.curName; b.textContent = st.curPub ? "公開から外す" : "公開サイトに載せる";
  $("vDel").hidden = !st.curName || st.curPub;                              // 公開中の動画は、先に公開から外す
}
$("vDel").onclick = async () => {
  if (!confirm("この動画のファイルを、この Mac から削除します（元に戻せません）。\n\n" + $("vtitle").textContent + "\n\nよろしいですか？")) return;
  try {
    await api("/api/media_delete", { name: st.curName });
    st.curName = null; st.current = null; $("video").pause(); $("video").removeAttribute("src"); $("video").load();
    $("vtitle").textContent = "動画"; $("vdl").hidden = true; pubBtn(); $("vPubMsg").textContent = "削除しました。"; loadList();
  } catch (e) { $("vPubMsg").textContent = e.message; }
};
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
$("vPub").onclick = async () => {
  $("vPub").disabled = true; $("vPubMsg").textContent = "公開サイトへ反映しています…";
  try {
    const r = await publishNow(st.curName, st.curPub, "この動画");
    if (r) { st.curPub = r.on; pubBtn(); loadList(); $("vPubMsg").innerHTML = (r.on ? "公開サイトへ反映しました" : "公開サイトから外しました") + "。表示されるまで約10分かかります（<a href=\"" + PUBLIC_GALLERY + "\" target=\"_blank\" rel=\"noopener\">公開サイトのギャラリー</a>）。"; }
    else $("vPubMsg").textContent = "";
  } catch (e) { $("vPubMsg").textContent = e.message; }
  $("vPub").disabled = false;
};
function show(meta, url) {
  st.current = url; st.curName = meta.name.replace(/\.mp4$/, ""); st.curPub = !!meta.published; $("vPubMsg").textContent = ""; pubBtn();
  $("vtitle").textContent = meta.label;
  $("video").src = url; $("video").play().catch(() => {});
  $("vdl").href = url; $("vdl").hidden = false; $("vdl").download = meta.name;
  if (meta.kind === "traj") {
    $("vnote").textContent = `後方流跡線の動画。降水: ${meta.window ? meta.window + "時間降水量" : "なし"}・コマの間隔 ${meta.step_min}分・${meta.fps}コマ/秒・${meta.size}　（作成 ${meta.created}）`;
  } else
  $("vnote").textContent = `高さ×${meta.exag}・上限${meta.ztop}km・しきい値 ${meta.th.join(" / ")} g/kg・1時間を${meta.sub}分割・${meta.size}　（作成 ${meta.created}）`;
  document.querySelectorAll("#list figure").forEach((f) => f.classList.toggle("on", f.dataset.url === url));
}
async function loadList() {
  let items = [];
  try { items = (await api("/api/vol_list")).items; } catch (e) { return; }
  const box = $("list"); box.innerHTML = "";
  if (!items.length) { box.textContent = "まだありません"; return; }
  for (const m of items) {
    const f = document.createElement("figure"); f.dataset.url = m.url; f.className = m.url === st.current ? "on" : "";
    f.innerHTML = `<img loading="lazy" src="${m.preview}" alt=""><figcaption>${m.published ? "【公開】 " : ""}${m.label}</figcaption>`;
    f.onclick = () => show(m, m.url);
    box.appendChild(f);
  }
}

async function load() {
  try { st.opts = await api("/api/traj_options"); } catch (e) { say("計算結果の一覧を取得できません: " + e.message + (/not found|404/.test(e.message) ? "　→ サーバーが古い可能性があります。ターミナルで bash webapp/start.sh を実行し直してください（停止は Ctrl+C）" : ""), true); return; }
  if (!st.opts.runs.length) { say("動画にできる WRF の結果がありません", true); return; }
  fillRun(); loadList();
  const j = await api("/api/vol_status").catch(() => ({ state: "idle" }));     // 実行中のジョブがあれば、続きを表示
  if (j.state !== "idle") drawJob(j);
  if (j.state === "running") poll();
}
$("run").onchange = fillDom; $("dom").onchange = fillTimes;
["t0", "t1", "sub", "size", "fps"].forEach((id) => { $(id).onchange = estimate; });
// ---------- 視点のプレビュー（ドラッグで回転。動画の間は、決めた視点で固定） ----------
let pvTimer = null, pvSeq = 0, drag = null;
function pvSchedule() { clearTimeout(pvTimer); pvTimer = setTimeout(pvUpdate, 450); }
async function pvUpdate() {
  if (!st.opts) return;
  const seq = ++pvSeq; $("pvBusy").hidden = false;
  try {
    const r = await api("/api/vol_preview", { key: $("run").value, dom: $("dom").value, k: +$("pvT").value, exag: +$("exag").value, ztop: +$("ztop").value,
      th: [0, 1, 2, 3].map((i) => +$("th" + i).value), elev: +$("elev").value, az: +$("az").value });
    if (seq === pvSeq) { $("pv").src = r.url; $("pvMsg").classList.remove("err"); }
  } catch (e) {
    if (/作成中/.test(e.message)) { setTimeout(pvSchedule, 700); return; }          // 前のプレビューを作っている間は、少し待ってやり直す
    $("pvMsg").textContent = "プレビューを作れません: " + e.message + (/not found|404/.test(e.message) ? "　→ サーバーが古い可能性があります。bash webapp/start.sh を実行し直してください" : "");
  }
  if (seq === pvSeq) $("pvBusy").hidden = true;
}
const wrap180 = (a) => ((((a + 180) % 360) + 360) % 360) - 180;
$("pv").addEventListener("pointerdown", (e) => { drag = { x: e.clientX, y: e.clientY, az: +$("az").value, el: +$("elev").value }; $("pv").setPointerCapture(e.pointerId); $("pv").style.cursor = "grabbing"; });
$("pv").addEventListener("pointermove", (e) => {
  if (!drag) return;
  $("az").value = Math.round(wrap180(drag.az - (e.clientX - drag.x) * 0.5));                  // 右へドラッグ＝シーンを右へ回す（カメラは反対へ）
  $("elev").value = Math.max(5, Math.min(85, Math.round(drag.el + (e.clientY - drag.y) * 0.3)));   // 下へドラッグ＝より真上から
});
const pvEnd = () => { if (!drag) return; drag = null; $("pv").style.cursor = "grab"; pvUpdate(); };
$("pv").addEventListener("pointerup", pvEnd); $("pv").addEventListener("pointercancel", pvEnd);
document.querySelectorAll(".pvAz").forEach((b) => { b.onclick = () => { $("az").value = b.dataset.az; pvUpdate(); }; });
["az", "elev", "pvT", "exag", "ztop", "th0", "th1", "th2", "th3"].forEach((id) => { $(id).onchange = pvSchedule; });
$("btnRun").onclick = start;
$("btnCancel").onclick = async () => { await api("/api/vol_cancel", {}); poll(); };
load();
