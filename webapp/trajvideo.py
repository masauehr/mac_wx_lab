"""後方流跡線の動画（mp4）を作る。

流跡線を計算し、時間を順方向（出発点 → 終点）に進めながら、
  左: 地図（地上の降水量・海岸線・領域の枠・軌跡・その時刻の空気塊の位置●）
  右: 高度・温位・雲水＋雨水の時間変化（いまの時刻に縦線）
を1コマずつ描いて、ffmpeg で動画にする。

使い方: python webapp/trajvideo.py <指定JSON> <出力mp4> [一時ディレクトリ]
  指定JSON: {"key":"2026112606/ok0327","end":"2026-11-26T18:00","points":[[26.3,127.8]],"zs":[500,1500],"hours":12,
             "window":1(降水の積算時間。0なら降水なし),"step_min":10,"fps":12,"size":"1280x720"}
画面（traj.html の「動画を作る」）からは、volapi.start_traj が、この指定JSONを書いてから起動する。
降水は1時間ごとの出力のため、間は前後の時刻の降水量を線形に混ぜている（本当の動きではない）。
"""
import json
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import trajapi  # noqa: E402
import trajectory as T  # noqa: E402


def rain_on_grid(F, t, win, lon, lat):
    """時刻 t までの win 時間降水量 [mm] を、緯度経度の格子（lon, lat は2次元）へ。粗い領域から細かい領域の順に上書き。
    どの領域にも無い所は NaN"""
    out = np.full(lon.shape, np.nan, dtype=np.float32)
    X, Y = F.inv.transform(lon, lat)
    for d, R in sorted(trajapi._rain_doms(F, t, win), key=lambda o: -o[0].dx):
        fx, fy = (X - d.x00) / d.dx, (Y - d.y00) / d.dx
        ok = (fx >= 0) & (fx <= d.nx - 1) & (fy >= 0) & (fy <= d.ny - 1)
        fxc, fyc = np.clip(fx, 0, d.nx - 1.001), np.clip(fy, 0, d.ny - 1.001)
        i, j = fxc.astype(int), fyc.astype(int)
        a, b = fxc - i, fyc - j
        V = (1 - a) * (1 - b) * R[j, i] + a * (1 - b) * R[j, i + 1] + (1 - a) * b * R[j + 1, i] + a * b * R[j + 1, i + 1]
        out[ok] = V[ok]
    return out


def main():
    prm = json.loads(Path(sys.argv[1]).read_text())
    out = Path(sys.argv[2])
    tmp = Path(sys.argv[3]) if len(sys.argv) > 3 else Path(tempfile.mkdtemp(prefix="trajvid_", dir=str(out.parent)))
    tmp.mkdir(parents=True, exist_ok=True)
    key = prm["key"]
    srcs = trajapi._sources()
    if key not in srcs:
        raise SystemExit("その計算結果が見つかりません")
    end, pts, zs, hours, dt = trajapi.parse_body(prm)
    win = int(prm.get("window", 1))
    step_min = float(prm.get("step_min", 10))
    fps = int(prm.get("fps", 12))
    w, h = (int(v) for v in str(prm.get("size", "1280x720")).split("x"))
    F = T.Field(srcs[key]["files"])
    if not (F.t0 <= end <= F.t_end):
        raise SystemExit("終点の時刻が、計算結果の範囲外です")
    starts = [(la, lo, z) for la, lo in pts for z in zs]
    res = T.trace_many(F, end, starts, hours, dt=dt)
    trajs = [dict(label=f"{la:.2f}N {lo:.2f}E {z:.0f}m", rec=rec[0]) for (la, lo, z), rec in zip(starts, res) if rec[0]]
    if not trajs:
        raise SystemExit("始点が、どの領域にも入っていません")
    for tr in trajs:                                          # 古い→新しい順（時間の順方向）に並べ直す
        tr["rec"] = sorted(tr["rec"], key=lambda r: -r["hours_before"])
        tr["hb"] = np.array([r["hours_before"] for r in tr["rec"]])
        tr["arr"] = {k: np.array([r[k] for r in tr["rec"]]) for k in ("lat", "lon", "z", "theta", "p")}
        tr["arr"]["wat"] = np.array([r["qc"] + r["qr"] for r in tr["rec"]])
    span_h = min(hours, max(float(tr["hb"].max()) for tr in trajs))
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.colors as mcolors
    import cartopy.crs as ccrs
    import cartopy.feature as cfeature
    plt.rcParams["font.family"] = ["Hiragino Sans", "DejaVu Sans"]
    colors = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf",
             "#0b3d91", "#b35c00", "#116611", "#8b0000"]
    # 地図の範囲: 軌跡の範囲＋余白
    la_all = np.concatenate([tr["arr"]["lat"] for tr in trajs])
    lo_all = np.concatenate([tr["arr"]["lon"] for tr in trajs])
    pad = max(0.5, 0.12 * max(np.ptp(la_all), np.ptp(lo_all)))
    ext = [lo_all.min() - pad, lo_all.max() + pad, la_all.min() - pad, la_all.max() + pad]
    # 降水の格子（約2km）
    step = 0.02
    glon, glat = np.meshgrid(np.arange(ext[0], ext[1], step), np.arange(ext[2], ext[3], step))
    lv = [v * trajapi.RAIN_SCALE.get(win, 1.0) for v in trajapi.RAIN_LEVELS]
    cmap = mcolors.ListedColormap(trajapi.RAIN_COLORS + ["#7a0050"])
    cmap.set_over("#7a0050")
    norm = mcolors.BoundaryNorm(lv + [1e9], cmap.N)
    rain_cache = {}

    def rain_at(T_):
        """時刻 T_（datetime, 整時刻）の降水量の格子（なければ None）"""
        if T_ not in rain_cache:
            if win and any(abs((x - T_).total_seconds()) < 1 for dom in F.doms for x in dom.times):
                rain_cache[T_] = rain_on_grid(F, T_, win, glon, glat)
            else:
                rain_cache[T_] = None
        return rain_cache[T_]

    def rain_blend(t):
        """時刻 t（datetime）の降水量。前後の整時刻の降水量を線形に混ぜる"""
        if not win:
            return None
        t0h = t.replace(minute=0, second=0, microsecond=0)
        f = (t - t0h).total_seconds() / 3600.0
        a = rain_at(t0h)
        if f < 1e-6:
            return a
        b = rain_at(t0h + timedelta(hours=1))
        if a is None or b is None:
            return a if b is None else b                       # 片方しか無い時刻は、ある方をそのまま使う
        return (1 - f) * a + f * b

    t_first = end - timedelta(hours=span_h)
    n_frames = int(round(span_h * 60 / step_min)) + 1
    hold = int(fps * 1.5)                                     # 最後の1.5秒は止める
    for n in range(n_frames + hold):
        k = min(n, n_frames - 1)
        t = t_first + timedelta(minutes=step_min * k)
        hb = (end - t).total_seconds() / 3600.0               # 終点から何時間前か（0 が終点）
        fig = plt.figure(figsize=(w / 100, h / 100), dpi=100)
        ax = fig.add_axes([0.035, 0.07, 0.56, 0.84], projection=ccrs.PlateCarree())
        ax.set_extent(ext, crs=ccrs.PlateCarree())
        ax.add_feature(cfeature.LAND, facecolor="#f2efe6", zorder=0)
        R = rain_blend(t)
        if R is not None:
            ax.pcolormesh(glon, glat, np.ma.masked_where(~(R >= lv[0]), R), cmap=cmap, norm=norm, shading="auto", alpha=0.8, zorder=1,
                          transform=ccrs.PlateCarree())
        ax.add_feature(cfeature.COASTLINE.with_scale("10m"), linewidth=0.8, zorder=3)
        ax.gridlines(draw_labels=True, linewidth=0.3, alpha=0.5)
        for d in F.doms:                                      # 領域の枠
            e = d.ds
            la_, lo_ = np.asarray(e["XLAT"][0]), np.asarray(e["XLONG"][0])
            edge = np.concatenate([np.c_[lo_[0, :], la_[0, :]], np.c_[lo_[:, -1], la_[:, -1]], np.c_[lo_[-1, ::-1], la_[-1, ::-1]], np.c_[lo_[::-1, 0], la_[::-1, 0]]])
            ax.plot(edge[:, 0], edge[:, 1], color={"d01": "#1a4fd0", "d02": "#d05a1a", "d03": "#1a9a4a"}.get(d.name, "gray"), linewidth=0.7, linestyle="--", zorder=2,
                    transform=ccrs.PlateCarree())
        for i, tr in enumerate(trajs):
            c = colors[i % len(colors)]
            lat, lon, hbs = tr["arr"]["lat"], tr["arr"]["lon"], tr["hb"]
            past = hbs >= hb - 1e-6                            # ここまでに通ってきた道（時間が古い側）
            ax.plot(lon, lat, color=c, linewidth=1.0, linestyle=":", zorder=4, transform=ccrs.PlateCarree())
            if past.sum() >= 2:
                ax.plot(lon[past], lat[past], color="white", linewidth=4.2, solid_capstyle="round", zorder=5, transform=ccrs.PlateCarree())
                ax.plot(lon[past], lat[past], color=c, linewidth=2.4, solid_capstyle="round", zorder=6, transform=ccrs.PlateCarree())
            if hbs.max() >= hb >= hbs.min() - 1e-6:            # いまの位置（軌跡がまだ始まっていない時刻は出さない）
                ax.plot(np.interp(-hb, -hbs, lon), np.interp(-hb, -hbs, lat), "o", markersize=11, markerfacecolor=c, markeredgecolor="k",
                        markeredgewidth=1.8, zorder=7, transform=ccrs.PlateCarree())
        jst = t + timedelta(hours=9)
        ax.set_title(f"後方流跡線  {srcs[key]['label']}   {t:%Y-%m-%d %H:%M} UTC（{jst:%d日 %H:%M} JST）　終点の {hb:.1f} 時間前" if hb > 1e-6 else
                     f"後方流跡線  {srcs[key]['label']}   {t:%Y-%m-%d %H:%M} UTC（{jst:%d日 %H:%M} JST）　終点", fontsize=10)
        if win and R is not None:
            sm = plt.cm.ScalarMappable(norm=norm, cmap=cmap)
            cb = fig.colorbar(sm, ax=ax, shrink=0.6, pad=0.07, extend="max", ticks=lv)
            cb.set_label(f"{win}時間降水量 [mm]（間は前後の時刻を線形に混ぜている）", fontsize=8)
            cb.ax.tick_params(labelsize=7)
        elif win:
            ax.text(0.02, 0.02, "この時刻の降水データがありません", transform=ax.transAxes, fontsize=8, bbox=dict(fc="white", alpha=0.7))
        for r, (key_, lab) in enumerate((("z", "高度 [m]"), ("theta", "温位 [K]"), ("wat", "雲水＋雨水 [g/kg]"))):
            a = fig.add_axes([0.66, 0.70 - r * 0.30, 0.32, 0.2])
            for i, tr in enumerate(trajs):
                c = colors[i % len(colors)]
                a.plot(-tr["hb"], tr["arr"][key_], color=c, linewidth=1.3, label=tr["label"])
                if tr["hb"].max() >= hb >= tr["hb"].min() - 1e-6:
                    a.plot(-hb, np.interp(-hb, -tr["hb"], tr["arr"][key_]), "o", color=c, markeredgecolor="k", markersize=6, zorder=5)
            a.axvline(-hb, color="k", linewidth=0.8)
            a.set_xlim(-span_h, 0)
            a.set_ylabel(lab, fontsize=8)
            a.tick_params(labelsize=7)
            a.grid(alpha=0.3)
            if r == 0:
                a.legend(fontsize=6, loc="upper left", ncol=1 if len(trajs) <= 6 else 2)
            if r == 2:
                a.set_xlabel("終点からの時間 [h]", fontsize=8)
        fig.savefig(tmp / f"f{n:04d}.png", dpi=100)
        plt.close(fig)
        print(f"\r{n + 1}/{n_frames + hold}", end="", flush=True)
    print()
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(fps), "-i", str(tmp / "f%04d.png"), "-pix_fmt", "yuv420p",
                    "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", str(out)], check=True)
    mid = tmp / f"f{(n_frames + hold) // 2:04d}.png"
    Path(str(out)[:-4] + "_preview.png").write_bytes(mid.read_bytes())
    for p in tmp.glob("f*.png"):
        p.unlink()
    try:
        tmp.rmdir()
    except OSError:
        pass
    print("動画:", out)


if __name__ == "__main__":
    main()
