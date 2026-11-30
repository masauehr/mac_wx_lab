"""WRF の出力から、後方流跡線（空気塊がどこから来たか）を計算する。

使い方（コマンド）:
  python webapp/trajectory.py <実験の出力ディレクトリ> --end 2026112618 --lat 26.3 --lon 127.8 \\
      --z 500,1500,3000 --hours 12 --out webapp/custom_out/traj_test.png
  <実験の出力ディレクトリ> は runs/<初期時刻>/wrfx/<実験ID>（wrfout_d01, wrfout_d02, ... を含む）
画面（http://127.0.0.1:8795/traj.html）からは、webapp/trajapi.py 経由でこのモジュールを使う。

方法:
  - 風 (u, v, w) を、水平は双一次・鉛直は高度で線形・時間は出力の前後フレームで線形に補間する
  - 時間を逆向きに、4次のルンゲ・クッタ法（RK4）で空気塊を動かす
  - 領域は細かいほうを優先し、範囲外・時間外なら粗い領域へ自動で切り替える（どの領域にも無ければ打ち切る）
  - 位置は、全領域に共通の Lambert 投影（メートル）で持つ。緯度経度へは pyproj で戻す
  - 地図投影の拡大率（map factor）は、約1なので無視している（試作）
  - 空気塊が地面より下へ入らないように、高度を地形＋10m で下げ止めする
  - 複数の空気塊は同じ時刻で一緒に進める（読み込んだフレームを共有して、読み込みを減らす）
"""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import netCDF4 as nc
import numpy as np
from pyproj import Transformer

G = 9.80665
EPOCH = "%Y-%m-%d_%H:%M:%S"
MARGIN = 3            # 領域の端から何格子を内側とみなすか（境界の緩和帯を避ける）
GROUPS = {"z": "w", "u": "w", "v": "w", "w": "w", "p": "s", "th": "s", "qv": "s", "qc": "s", "qr": "s"}   # 読み込みの単位（風の組・スカラーの組）


class Out(Exception):
    """どの領域にも入らない（空間・時間とも）"""


def _proj(ds):
    """WRF の Lambert 投影（球面・半径6370km）。全領域で共通"""
    return Transformer.from_crs(
        f"+proj=lcc +lat_1={ds.TRUELAT1} +lat_2={ds.TRUELAT2} +lat_0={ds.MOAD_CEN_LAT} +lon_0={ds.STAND_LON} +a=6370000 +b=6370000 +units=m +no_defs",
        "EPSG:4326", always_xy=True)


class Dom:
    """1つの領域（wrfout ファイル1つ）"""

    def __init__(self, name, path):
        self.name = name
        self.path = Path(path)
        self.ds = nc.Dataset(path)
        ds = self.ds
        self.dx = float(ds.DX)
        self.nx, self.ny, self.nz = ds.dimensions["west_east"].size, ds.dimensions["south_north"].size, ds.dimensions["bottom_top"].size
        self.times = [datetime.strptime("".join(c.decode() for c in r), EPOCH) for r in ds["Times"][:]]
        self.fwd = _proj(ds)                                   # 投影(m) → 緯度経度
        self.inv = Transformer.from_crs(self.fwd.target_crs, self.fwd.source_crs, always_xy=True)   # 緯度経度 → 投影(m)
        lon0, lat0 = float(ds["XLONG"][0, 0, 0]), float(ds["XLAT"][0, 0, 0])
        self.x00, self.y00 = self.inv.transform(lon0, lat0)      # 質量点 (0,0) の投影座標
        self.hgt = np.asarray(ds["HGT"][0], dtype=np.float32)
        self._cache = {}

    def outline(self, n=40):
        """領域の外周（緯度経度）。画面に枠を描くため"""
        la, lo = np.asarray(self.ds["XLAT"][0]), np.asarray(self.ds["XLONG"][0])
        edge = np.concatenate([np.c_[lo[0, :], la[0, :]], np.c_[lo[:, -1], la[:, -1]], np.c_[lo[-1, ::-1], la[-1, ::-1]], np.c_[lo[::-1, 0], la[::-1, 0]]])
        step = max(1, len(edge) // n)
        return [[float(a), float(b)] for b, a in edge[::step]] + [[float(edge[0][1]), float(edge[0][0])]]   # [緯度, 経度]

    def _load(self, k, group):
        ds = self.ds
        f = {}
        if group == "w":
            ph = (np.asarray(ds["PH"][k]) + np.asarray(ds["PHB"][k])) / G          # 鉛直に半整数（stag）の高度
            f["z"] = (0.5 * (ph[:-1] + ph[1:])).astype(np.float32)                  # 質量面の高度
            U, V, W = np.asarray(ds["U"][k]), np.asarray(ds["V"][k]), np.asarray(ds["W"][k])
            f["u"] = (0.5 * (U[:, :, :-1] + U[:, :, 1:])).astype(np.float32)
            f["v"] = (0.5 * (V[:, :-1, :] + V[:, 1:, :])).astype(np.float32)
            f["w"] = (0.5 * (W[:-1] + W[1:])).astype(np.float32)
        else:
            f["p"] = (np.asarray(ds["P"][k]) + np.asarray(ds["PB"][k])).astype(np.float32)
            f["th"] = (np.asarray(ds["T"][k]) + 300.0).astype(np.float32)           # 温位（K）
            for key, var in (("qv", "QVAPOR"), ("qc", "QCLOUD"), ("qr", "QRAIN")):
                f[key] = np.asarray(ds[var][k], dtype=np.float32)
        return f

    def get(self, k, name):
        """k 番目の出力の、質量点に直した3次元の場 name。最近の数個だけ保持"""
        g = GROUPS[name]
        if (k, g) not in self._cache:
            if len(self._cache) >= 8:
                self._cache.pop(next(iter(self._cache)))
            self._cache[(k, g)] = self._load(k, g)
        return self._cache[(k, g)][name]

    def inside(self, x, y):
        fx, fy = (x - self.x00) / self.dx, (y - self.y00) / self.dx
        return MARGIN <= fx <= self.nx - 1 - MARGIN and MARGIN <= fy <= self.ny - 1 - MARGIN

    def sample(self, k, x, y, z, names):
        """フレーム k で、(x, y, z) の値を補間する（水平は双一次、鉛直は各列の高度で線形）"""
        fx, fy = (x - self.x00) / self.dx, (y - self.y00) / self.dx
        i0, j0 = int(np.floor(fx)), int(np.floor(fy))
        wx, wy = fx - i0, fy - j0
        Z = self.get(k, "z")
        arr = {n: self.get(k, n) for n in names}
        out = {n: 0.0 for n in names}
        for dj, di, wt in ((0, 0, (1 - wx) * (1 - wy)), (0, 1, wx * (1 - wy)), (1, 0, (1 - wx) * wy), (1, 1, wx * wy)):
            zc = Z[:, j0 + dj, i0 + di]
            for n in names:
                out[n] += wt * np.interp(z, zc, arr[n][:, j0 + dj, i0 + di])
        return out

    def terrain(self, x, y):
        fx, fy = (x - self.x00) / self.dx, (y - self.y00) / self.dx
        i0, j0 = int(np.floor(fx)), int(np.floor(fy))
        wx, wy = fx - i0, fy - j0
        h = self.hgt
        return float((1 - wx) * (1 - wy) * h[j0, i0] + wx * (1 - wy) * h[j0, i0 + 1] + (1 - wx) * wy * h[j0 + 1, i0] + wx * wy * h[j0 + 1, i0 + 1])


class Field:
    """複数領域をまとめて、(x, y, z, t) の風などを返す。tは基準時刻からの秒"""

    def __init__(self, source):
        """source: wrfout_d0* を含むディレクトリ、または [(領域名, ファイル), ...]"""
        if isinstance(source, (str, Path)):
            run_dir = Path(source)
            pairs = [("d" + p.name[-2:], p) for p in sorted(run_dir.glob("wrfout_d0*"))]
            if not pairs:
                raise FileNotFoundError(f"{run_dir} に wrfout_d0* がありません")
        else:
            pairs = list(source)
        doms = [Dom(n, p) for n, p in pairs]
        self.doms = sorted(doms, key=lambda d: d.dx)             # 細かい順
        self.t0 = min(d.times[0] for d in doms)                 # 基準時刻（最も早いフレーム＝親の初期時刻）
        self.t_end = max(d.times[-1] for d in doms)
        self.proj = doms[0].fwd
        self.inv = doms[0].inv
        self._ts = {d.name: [self.secs(a) for a in d.times] for d in doms}

    def secs(self, dt):
        return (dt - self.t0).total_seconds()

    def pick(self, x, y, t):
        """時刻 t に、点 (x, y) を含み時間も覆う、最も細かい領域と、前後のフレームを返す"""
        for d in self.doms:
            ts = self._ts[d.name]
            if ts[0] <= t <= ts[-1] and d.inside(x, y):
                k = int(np.searchsorted(ts, t, side="right") - 1)
                k = min(k, len(ts) - 2)
                w = (t - ts[k]) / (ts[k + 1] - ts[k])
                return d, k, w
        raise Out("どの領域にも入りません")

    def sample(self, x, y, z, t, names):
        d, k, w = self.pick(x, y, t)
        a, b = d.sample(k, x, y, z, names), d.sample(k + 1, x, y, z, names)
        return {n: (1 - w) * a[n] + w * b[n] for n in names}, d

    def vel(self, x, y, z, t):
        s, _ = self.sample(x, y, z, t, ("u", "v", "w"))
        return s["u"], s["v"], s["w"]


def _step(F, x, y, z, t, dt):
    """RK4 で1ステップ（dt は負なら時間を遡る）"""
    k1 = F.vel(x, y, z, t)
    k2 = F.vel(x + 0.5 * dt * k1[0], y + 0.5 * dt * k1[1], z + 0.5 * dt * k1[2], t + 0.5 * dt)
    k3 = F.vel(x + 0.5 * dt * k2[0], y + 0.5 * dt * k2[1], z + 0.5 * dt * k2[2], t + 0.5 * dt)
    k4 = F.vel(x + dt * k3[0], y + dt * k3[1], z + dt * k3[2], t + dt)
    return (x + dt / 6 * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0]),
            y + dt / 6 * (k1[1] + 2 * k2[1] + 2 * k3[1] + k4[1]),
            z + dt / 6 * (k1[2] + 2 * k2[2] + 2 * k3[2] + k4[2]))


def trace_many(F, end, starts, hours, dt=60.0, save=300.0, progress=None):
    """終点 (end 時刻) から hours 時間さかのぼる。starts は [(lat, lon, z[m]), ...]。
    全部の空気塊を同じ時刻で一緒に進める。戻り値は [(記録のリスト（新しい→古い順）, 打ち切りの理由), ...]"""
    t_end = F.secs(end)
    t_stop = t_end - hours * 3600.0
    ps = []
    for lat, lon, z in starts:
        x, y = F.inv.transform(lon, lat)
        ps.append(dict(x=x, y=y, z=float(z), alive=True, rec=[], reason="指定時間まで"))
    t, next_save = t_end, t_end
    while any(p["alive"] for p in ps):
        for p in ps:
            if not p["alive"]:
                continue
            try:
                s, d = F.sample(p["x"], p["y"], p["z"], t, ("p", "th", "qv", "qc", "qr")) if t <= next_save + 1e-6 else (None, None)
                if s is None:
                    F.pick(p["x"], p["y"], t)            # 範囲の確認だけ
            except Out:
                p["alive"], p["reason"] = False, "領域の外に出たため打ち切り"
                continue
            if s is not None:
                lo, la = F.proj.transform(p["x"], p["y"])
                p["rec"].append(dict(t=F.t0.replace(tzinfo=timezone.utc).timestamp() + t, hours_before=(t_end - t) / 3600.0, lat=float(la), lon=float(lo), z=float(p["z"]),
                                     p=float(s["p"]) / 100.0, theta=float(s["th"]), qv=float(s["qv"]) * 1000, qc=float(s["qc"]) * 1000,
                                     qr=float(s["qr"]) * 1000, dom=d.name))
        if t <= next_save + 1e-6:
            next_save = t - save
        if t <= t_stop + 1e-6:
            break
        step = max(-dt, t_stop - t)               # 負の向きへ。最後は指定時間にぴったり合わせる
        for p in ps:
            if not p["alive"]:
                continue
            try:
                p["x"], p["y"], p["z"] = _step(F, p["x"], p["y"], p["z"], t, step)
                dd, _, _ = F.pick(p["x"], p["y"], t + step)
                p["z"] = max(p["z"], dd.terrain(p["x"], p["y"]) + 10.0)       # 地面より下へは入らない
            except Out:
                p["alive"], p["reason"] = False, "領域の外に出たため打ち切り"
        t += step
        if progress:
            progress((t_end - t) / max(1.0, t_end - t_stop))
    return [(p["rec"], p["reason"]) for p in ps]


def trace(F, end, lat, lon, z, hours, dt=60.0, save=300.0):
    """1つの空気塊（互換用）"""
    return trace_many(F, end, [(lat, lon, z)], hours, dt, save)[0]


def plot(F, trajs, out, title):
    """地図（軌跡を時刻で着色）と、高度・温位・水物質の時間変化を描く"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import cartopy.crs as ccrs
    import cartopy.feature as cfeature
    plt.rcParams["font.family"] = ["Hiragino Sans", "DejaVu Sans"]
    fig = plt.figure(figsize=(14, 7))
    ax = fig.add_axes([0.04, 0.08, 0.50, 0.82], projection=ccrs.PlateCarree())
    allp = [r for tr in trajs for r in tr["rec"]]
    lo = [r["lon"] for r in allp]
    la = [r["lat"] for r in allp]
    pad = 0.4
    ax.set_extent([min(lo) - pad, max(lo) + pad, min(la) - pad, max(la) + pad], crs=ccrs.PlateCarree())
    ax.add_feature(cfeature.LAND, facecolor="#f0ede4")
    ax.add_feature(cfeature.COASTLINE.with_scale("10m"), linewidth=0.7)
    ax.gridlines(draw_labels=True, linewidth=0.3, alpha=0.5)
    colors = {"d01": "#1a4fd0", "d02": "#d05a1a", "d03": "#1a9a4a"}
    for d in F.doms:                                              # 領域の枠
        e = d.ds
        la_, lo_ = np.asarray(e["XLAT"][0]), np.asarray(e["XLONG"][0])
        edge = np.concatenate([np.c_[lo_[0, :], la_[0, :]], np.c_[lo_[:, -1], la_[:, -1]], np.c_[lo_[-1, ::-1], la_[-1, ::-1]], np.c_[lo_[::-1, 0], la_[::-1, 0]]])
        ax.plot(edge[:, 0], edge[:, 1], color=colors.get(d.name, "gray"), linewidth=0.8, linestyle="--")
    cmap = plt.get_cmap("viridis_r")
    maxh = max(r["hours_before"] for r in allp) or 1
    for n, tr in enumerate(trajs):
        rec = tr["rec"]
        h = np.array([r["hours_before"] for r in rec])
        ax.scatter([r["lon"] for r in rec], [r["lat"] for r in rec], c=h, cmap=cmap, vmin=0, vmax=maxh, s=10, zorder=3,
                   transform=ccrs.PlateCarree())
        ax.plot([r["lon"] for r in rec], [r["lat"] for r in rec], color="k", linewidth=0.5, zorder=2, transform=ccrs.PlateCarree())
        ax.plot(rec[0]["lon"], rec[0]["lat"], marker="*", color="red", markersize=11, zorder=4, transform=ccrs.PlateCarree())
        ax.text(rec[0]["lon"], rec[0]["lat"], f" {tr['z0']:.0f}m", fontsize=8, color="red", transform=ccrs.PlateCarree())
    sm = plt.cm.ScalarMappable(cmap=cmap, norm=plt.Normalize(0, maxh))
    fig.colorbar(sm, ax=ax, shrink=0.7, pad=0.06, label="終点から何時間前か")
    ax.set_title(title, fontsize=11)
    for n, (key, lab) in enumerate((("z", "高度 [m]"), ("theta", "温位 [K]"), ("wat", "雲水＋雨水 [g/kg]"))):
        a = fig.add_axes([0.62, 0.70 - n * 0.30, 0.35, 0.22])
        for tr in trajs:
            rec = tr["rec"]
            h = [-r["hours_before"] for r in rec]
            v = [r["qc"] + r["qr"] for r in rec] if key == "wat" else [r[key] for r in rec]
            a.plot(h, v, label=tr.get("label") or f"{tr['z0']:.0f}m")
        a.set_ylabel(lab)
        a.grid(alpha=0.3)
        if n == 0:
            a.legend(title="終点", fontsize=8)
        if n == 2:
            a.set_xlabel("終点からの時間 [h]")
    fig.savefig(out, dpi=110)
    plt.close(fig)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_dir")
    ap.add_argument("--end", required=True, help="終点の時刻 YYYYMMDDHH（UTC）")
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lon", type=float, required=True)
    ap.add_argument("--z", default="500,1500,3000", help="終点の高度 [m]（カンマ区切り）")
    ap.add_argument("--hours", type=float, default=12.0)
    ap.add_argument("--dt", type=float, default=60.0, help="時間刻み [s]")
    ap.add_argument("--out", default="webapp/custom_out/traj_test.png")
    ap.add_argument("--json", default="")
    a = ap.parse_args()
    F = Field(a.run_dir)
    end = datetime.strptime(a.end, "%Y%m%d%H")
    zs = [float(s) for s in a.z.split(",")]
    res = trace_many(F, end, [(a.lat, a.lon, z0) for z0 in zs], a.hours, dt=a.dt)
    trajs = []
    for z0, (rec, reason) in zip(zs, res):
        print(f"z0={z0:.0f}m: {len(rec)}点、{rec[-1]['hours_before']:.1f}時間前まで（{reason}）、"
              f"始点 {rec[-1]['lat']:.2f}N {rec[-1]['lon']:.2f}E 高度{rec[-1]['z']:.0f}m 領域{rec[-1]['dom']}")
        trajs.append(dict(z0=z0, reason=reason, rec=rec))
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    plot(F, trajs, a.out, f"後方流跡線  終点 {a.end}UTC  {a.lat:.2f}N {a.lon:.2f}E  （{a.hours:g}時間さかのぼる）")
    if a.json:
        Path(a.json).write_text(json.dumps(trajs, ensure_ascii=False))
    print("出力:", a.out)


if __name__ == "__main__":
    main()
