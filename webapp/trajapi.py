"""後方流跡線の画面（traj.html）用のAPI。server.py から呼ばれる。

- options(): 流跡線を計算できる WRF の結果（初期時刻・実験・領域・時刻の範囲・領域の枠）の一覧
- compute(body): 指定した終点から後方流跡線を計算して返す（必要なら図(PNG)も作る）
計算に使うファイルは、options() にあるものだけ（画面から渡された文字列でファイルを開かない）。
"""
import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import trajectory as T

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
_lock = threading.Lock()                 # netCDF4 は複数スレッドで同時に使わない
_opt = {"sig": None, "v": None}
_fields = {}                              # キー → Field（最近の2つだけ保持）


def _sources():
    """{キー: dict(init, id, label, files=[(領域名, パス), ...])}。完成した計算（wrfout がリンクされたもの）だけ"""
    out = {}
    for rd in sorted((ROOT / "runs").glob("[0-9]*")):
        init = rd.name
        ctl = rd / "wrf" / "wrfout"
        if ctl.exists():
            out[f"{init}/ctl"] = dict(init=init, id="ctl", label="対照 WRF 9km", files=[("d01", ctl)])
        for cj in sorted((rd / "wrfx").glob("*/case.json")):
            cid = cj.parent.name
            try:
                cfg = json.loads(cj.read_text())["cfg"]
            except (ValueError, KeyError):
                continue
            files = [(f"d{i:02d}", cj.parent / f"wrfout_d{i:02d}") for i in range(1, len(cfg["domains"]) + 1)]
            files = [(n, p) for n, p in files if p.exists()]
            if files:
                out[f"{init}/{cid}"] = dict(init=init, id=cid, label=cfg.get("label", cid), files=files)
    return out


def _iso(dt):
    return dt.replace(tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M")


def _field(key, src):
    """Field を作る（作ったものは最近の2つだけ保持）。呼び出し側で _lock を取っていること"""
    sig = tuple(str(p.resolve()) + str(p.resolve().stat().st_mtime_ns) for _, p in src["files"])
    f = _fields.get(key)
    if f is not None and f[0] == sig:
        return f[1]
    if f is not None:
        _close(f[1])
    while len(_fields) >= 2:
        old = _fields.pop(next(iter(_fields)))
        _close(old[1])
    F = T.Field(src["files"])
    _fields[key] = (sig, F)
    return F


def _close(F):
    for d in F.doms:
        try:
            d.ds.close()
        except Exception:  # noqa: BLE001
            pass


def options():
    with _lock:
        srcs = _sources()
        sig = tuple((k, tuple(str(p.resolve().stat().st_mtime_ns) for _, p in v["files"])) for k, v in srcs.items())
        if _opt["sig"] == sig:
            return _opt["v"]
        runs = []
        for key, s in srcs.items():
            F = _field(key, s)
            runs.append(dict(key=key, init=s["init"], id=s["id"], label=s["label"], first=_iso(F.t0), last=_iso(F.t_end),
                             domains=[dict(name=d.name, dx=d.dx, first=_iso(d.times[0]), last=_iso(d.times[-1]), times=[_iso(x) for x in d.times], outline=d.outline())
                                      for d in F.doms]))
        v = dict(runs=sorted(runs, key=lambda r: (len(r["domains"]), r["init"], r["id"]), reverse=True))   # ネストのあるものを先頭に
        _opt["sig"], _opt["v"] = sig, v
        return v


def parse_body(body):
    """流跡線の指定（終点の時刻・始点・高度・時間）を検査して、(end, pts, zs, hours, dt) にする"""
    try:
        end = datetime.strptime(str(body["end"])[:16], "%Y-%m-%dT%H:%M")
        pts = [(float(p[0]), float(p[1])) for p in body["points"]]
        zs = [float(z) for z in body["zs"]]
        hours = float(body.get("hours", 12))
        dt = float(body.get("dt", 60))
    except (KeyError, TypeError, ValueError, IndexError):
        raise ValueError("指定が正しくありません（終点の時刻・地点・高度・時間）")
    if not (1 <= len(pts) <= 12 and 1 <= len(zs) <= 8 and len(pts) * len(zs) <= 16):
        raise ValueError("始点は12地点まで、高度は8個まで、合計16本までです")
    if not (0 < hours <= 48 and 10 <= dt <= 120):
        raise ValueError("さかのぼる時間は 0〜48時間、時間刻みは 10〜120秒にしてください")
    if any(not (-90 <= a <= 90 and -180 <= b <= 180) for a, b in pts) or any(not (0 <= z <= 20000) for z in zs):
        raise ValueError("緯度経度・高度が範囲外です")
    return end, pts, zs, hours, dt


def compute(body):
    key = str(body.get("key", ""))
    srcs = _sources()
    if key not in srcs:
        raise ValueError("その計算結果が見つかりません")
    end, pts, zs, hours, dt = parse_body(body)
    t0 = time.time()
    with _lock:
        F = _field(key, srcs[key])
        if not (F.t0 <= end <= F.t_end):
            raise ValueError(f"終点の時刻は {_iso(F.t0)} 〜 {_iso(F.t_end)} UTC の範囲にしてください")
        starts = [(la, lo, z) for la, lo in pts for z in zs]
        res = T.trace_many(F, end, starts, hours, dt=dt)
        trajs = []
        for (la, lo, z), (rec, reason) in zip(starts, res):
            if not rec:
                reason = "始点が、どの領域にも入っていません（この時刻に計算領域のある場所を選んでください）"
            trajs.append(dict(lat0=la, lon0=lo, z0=z, label=f"{la:.2f}N {lo:.2f}E {z:.0f}m", reason=reason, rec=rec))
        url = None
        if body.get("png") and any(t["rec"] for t in trajs):
            out = HERE / "custom_out" / f"traj_{int(time.time())}.png"
            out.parent.mkdir(exist_ok=True)
            T.plot(F, [t for t in trajs if t["rec"]], out, f"後方流跡線  {srcs[key]['label']}  終点 {end:%Y-%m-%d %H}UTC（{hours:g}時間さかのぼる）")
            url = f"/custom_out/{out.name}"
            out.with_suffix(".json").write_text(json.dumps(dict(
                kind="trajpng", label=f"後方流跡線　{srcs[key]['label']}（{srcs[key]['init']}）終点 {end:%Y-%m-%d %H}UTC・{hours:g}時間さかのぼる・{sum(1 for t in trajs if t['rec'])}本",
                created=time.strftime("%Y-%m-%d %H:%M:%S")), ensure_ascii=False))
    return dict(trajs=trajs, png=url, elapsed=round(time.time() - t0, 1), end=_iso(end), hours=hours)


# ---------- 地上の降水量の平面図（地図に重ねる画像） ----------
RAIN_LEVELS = [0.1, 1, 5, 10, 20, 30, 50, 80]                        # 1時間降水量 [mm] の区切り（気象庁の配色に近い）
RAIN_COLORS = ["#d9efff", "#a0d2ff", "#2182ff", "#0041ff", "#faf500", "#ff9900", "#ff2800", "#b40068"]
RAIN_SCALE = {1: 1.0, 3: 2.0, 6: 3.0}                                # 積算時間ごとに区切りを広げる


def _hex(c):
    return [int(c[i:i + 2], 16) for i in (1, 3, 5)]


def rain(body):
    """終点の時刻までの1・3・6時間降水量（積算の差）を、領域ごとの透明PNG（緯度経度の範囲つき）で返す。
    Leaflet の imageOverlay は、緯度をメルカトル座標で線形に配置するので、画像の行もメルカトル座標で等間隔に作る"""
    import hashlib
    import numpy as np
    from PIL import Image
    key = str(body.get("key", ""))
    srcs = _sources()
    if key not in srcs:
        raise ValueError("その計算結果が見つかりません")
    try:
        t = datetime.strptime(str(body["end"])[:16], "%Y-%m-%dT%H:%M")
        win = int(body.get("window", 1))
    except (KeyError, ValueError, TypeError):
        raise ValueError("終点の時刻と積算時間を指定してください")
    if win not in RAIN_SCALE:
        raise ValueError("積算時間は 1・3・6 時間のいずれかにしてください")
    lv = [v * RAIN_SCALE[win] for v in RAIN_LEVELS]
    lut = np.array([[0, 0, 0, 0]] + [_hex(c) + [255] for c in RAIN_COLORS], dtype=np.uint8)
    OUT = HERE / "custom_out"
    OUT.mkdir(exist_ok=True)
    layers = []
    with _lock:
        F = _field(key, srcs[key])
        for d in sorted(F.doms, key=lambda d: -d.dx):                # 粗い領域から（細かい領域を上に重ねる）
            i1 = next((i for i, x in enumerate(d.times) if abs((x - t).total_seconds()) < 1), None)
            i0 = next((i for i, x in enumerate(d.times) if abs((t - x).total_seconds() - win * 3600) < 1), None)
            if i1 is None or i0 is None:
                continue                                              # この領域には、その時刻・積算の期間が無い（開始前など）
            sig = hashlib.md5(f"{key}|{d.name}|{t:%Y%m%d%H%M}|{win}|{d.path.stat().st_mtime_ns}".encode()).hexdigest()[:12]
            png = OUT / f"rain_{sig}.png"
            la, lo = np.asarray(d.ds["XLAT"][0]), np.asarray(d.ds["XLONG"][0])
            s, n, w, e = float(la.min()), float(la.max()), float(lo.min()), float(lo.max())
            if not png.exists():
                ds = d.ds
                R = (np.asarray(ds["RAINC"][i1]) + np.asarray(ds["RAINNC"][i1])) - (np.asarray(ds["RAINC"][i0]) + np.asarray(ds["RAINNC"][i0]))
                R = np.maximum(R, 0).astype(np.float32)
                step = d.dx / 111320.0 * 0.7                           # 格子より少し細かく
                W = int(min(1500, max(50, round((e - w) / (step / max(0.2, np.cos(np.radians((s + n) / 2))))))))
                ym = lambda p: np.log(np.tan(np.pi / 4 + np.radians(p) / 2))
                y_top, y_bot = ym(n), ym(s)
                H = int(min(1500, max(50, round(W * (y_top - y_bot) / np.radians(e - w)))))
                ys = np.linspace(y_top, y_bot, H)
                lat = np.degrees(2 * np.arctan(np.exp(ys)) - np.pi / 2)
                lon = np.linspace(w, e, W)
                LON, LAT = np.meshgrid(lon, lat)
                X, Y = F.inv.transform(LON, LAT)
                fx, fy = (X - d.x00) / d.dx, (Y - d.y00) / d.dx
                ok = (fx >= 0) & (fx <= d.nx - 1) & (fy >= 0) & (fy <= d.ny - 1)
                fxc, fyc = np.clip(fx, 0, d.nx - 1.001), np.clip(fy, 0, d.ny - 1.001)
                i, j = fxc.astype(int), fyc.astype(int)
                a, b = fxc - i, fyc - j
                V = (1 - a) * (1 - b) * R[j, i] + a * (1 - b) * R[j, i + 1] + (1 - a) * b * R[j + 1, i] + a * b * R[j + 1, i + 1]
                idx = np.digitize(V, lv)                              # 0 は最小の区切り未満（透明）
                img = lut[idx]
                img[~ok] = 0
                Image.fromarray(img, "RGBA").save(png, optimize=True)
            layers.append(dict(dom=d.name, dx=d.dx, url=f"/custom_out/{png.name}", bounds=[[s, w], [n, e]]))
    legend = [dict(label=f"{lv[k]:g}〜" if k == len(lv) - 1 else f"{lv[k]:g}〜{lv[k + 1]:g}", color=RAIN_COLORS[k]) for k in range(len(lv))]
    return dict(layers=layers, legend=legend, window=win, end=_iso(t))


# ---------- 降水の濃い所を始点にする（クリック地点の降水量・半径内の最大・上位の極大） ----------
def _rain_doms(F, t, win):
    """時刻 t までの win 時間降水量の場を持つ領域を、細かい順に [(領域, 降水量の2次元配列[mm])] で返す"""
    import numpy as np
    out = []
    for d in F.doms:                                              # F.doms は細かい順
        i1 = next((i for i, x in enumerate(d.times) if abs((x - t).total_seconds()) < 1), None)
        i0 = next((i for i, x in enumerate(d.times) if abs((t - x).total_seconds() - win * 3600) < 1), None)
        if i1 is None or i0 is None:
            continue
        ds = d.ds
        R = (np.asarray(ds["RAINC"][i1]) + np.asarray(ds["RAINNC"][i1])) - (np.asarray(ds["RAINC"][i0]) + np.asarray(ds["RAINNC"][i0]))
        out.append((d, np.maximum(R, 0).astype(np.float32)))
    return out


def rain_at(body):
    """mode='point': クリック地点の降水量と、半径 radius_km 内で降水量が最大の地点。
    mode='peaks': 降水量の極大を、強い順に最大 n か所（互いに sep_km 以上離す）。細かい領域のうち、その時刻のデータがあるものを使う"""
    import numpy as np
    key = str(body.get("key", ""))
    srcs = _sources()
    if key not in srcs:
        raise ValueError("その計算結果が見つかりません")
    try:
        t = datetime.strptime(str(body["end"])[:16], "%Y-%m-%dT%H:%M")
        win = int(body.get("window", 1))
        mode = str(body.get("mode", "point"))
    except (KeyError, ValueError, TypeError):
        raise ValueError("時刻と積算時間を指定してください")
    if win not in RAIN_SCALE or mode not in ("point", "peaks"):
        raise ValueError("積算時間は 1・3・6 時間、mode は point か peaks にしてください")
    with _lock:
        F = _field(key, srcs[key])
        doms = _rain_doms(F, t, win)
        if not doms:
            return dict(value=None, window=win, end=_iso(t))
        if mode == "peaks":
            n = max(1, min(6, int(body.get("n", 3))))
            sep = max(5.0, min(100.0, float(body.get("sep_km", 20))))
            d, R = doms[0]
            R = R.copy()
            m = 5                                                  # 境界の緩和帯は避ける
            R[:m], R[-m:], R[:, :m], R[:, -m:] = -1, -1, -1, -1
            la, lo = np.asarray(d.ds["XLAT"][0]), np.asarray(d.ds["XLONG"][0])
            jj, ii = np.mgrid[0:d.ny, 0:d.nx]
            peaks = []
            for _ in range(n):
                j, i = np.unravel_index(int(np.argmax(R)), R.shape)
                v = float(R[j, i])
                if v < RAIN_LEVELS[0] * RAIN_SCALE[win]:
                    break                                          # これ以上、降水のある所がない
                peaks.append(dict(lat=float(la[j, i]), lon=float(lo[j, i]), value=round(v, 1)))
                R[np.hypot(jj - j, ii - i) * d.dx / 1000.0 <= sep] = -1
            return dict(mode="peaks", dom=d.name, dx=d.dx, peaks=peaks, window=win, end=_iso(t))
        try:
            lat, lon = float(body["lat"]), float(body["lon"])
            rad = max(0.0, min(50.0, float(body.get("radius_km", 0))))
        except (KeyError, ValueError, TypeError):
            raise ValueError("緯度経度を指定してください")
        x, y = F.inv.transform(lon, lat)
        for d, R in doms:                                          # 地点を含む、最も細かい領域
            fx, fy = (x - d.x00) / d.dx, (y - d.y00) / d.dx
            if 0 <= fx <= d.nx - 1 and 0 <= fy <= d.ny - 1:
                break
        else:
            return dict(value=None, window=win, end=_iso(t))
        i, j = int(min(fx, d.nx - 1.001)), int(min(fy, d.ny - 1.001))
        a, b = fx - i, fy - j
        val = float((1 - a) * (1 - b) * R[j, i] + a * (1 - b) * R[j, i + 1] + (1 - a) * b * R[j + 1, i] + a * b * R[j + 1, i + 1])
        out = dict(value=round(val, 1), dom=d.name, dx=d.dx, window=win, end=_iso(t))
        if rad > 0:
            la, lo = np.asarray(d.ds["XLAT"][0]), np.asarray(d.ds["XLONG"][0])
            w = int(np.ceil(rad * 1000.0 / d.dx)) + 1
            j0, j1, i0, i1 = max(0, j - w), min(d.ny, j + w + 1), max(0, i - w), min(d.nx, i + w + 1)
            jj, ii = np.mgrid[j0:j1, i0:i1]
            dist = np.hypot((ii + 0.0 - fx), (jj + 0.0 - fy)) * d.dx / 1000.0
            sub = np.where(dist <= rad, R[j0:j1, i0:i1], -1.0)
            k = np.unravel_index(int(np.argmax(sub)), sub.shape)
            jm, im = j0 + k[0], i0 + k[1]
            out["snap"] = dict(lat=float(la[jm, im]), lon=float(lo[jm, im]), value=round(float(R[jm, im]), 1), radius_km=rad)
        return out
