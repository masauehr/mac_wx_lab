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


def compute(body):
    key = str(body.get("key", ""))
    srcs = _sources()
    if key not in srcs:
        raise ValueError("その計算結果が見つかりません")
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
    return dict(trajs=trajs, png=url, elapsed=round(time.time() - t0, 1), end=_iso(end), hours=hours)
