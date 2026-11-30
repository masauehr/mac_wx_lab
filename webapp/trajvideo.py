"""後方流跡線の動画（mp4）を作る。

流跡線を計算し、時間を順方向（出発点 → 終点）に進めながら、
  左: 地図（地上の降水量・海岸線・領域の枠・軌跡・その時刻の空気塊の位置●）
  右: 高度・温位・雲水＋雨水の時間変化（いまの時刻に縦線）
を1コマずつ描いて、ffmpeg で動画にする。

使い方: python webapp/trajvideo.py <指定JSON> <出力mp4> [一時ディレクトリ]
  指定JSON: {"key":"2026112606/ok0327","end":"2026-11-26T18:00","points":[[26.3,127.8]],"zs":[500,1500],"hours":12,
             "window":1(降水の積算時間。0なら降水なし),"step_min":10,"fps":12,"size":"1280x720",
             "labels":1(高度ラベル。0=なし 1=重なるものを間引いて表示 2=1時間ごとに全部),
             "extent":{"mode":"traj"(軌跡に合わせる。既定) | "domain","name":"d01"(その領域の全体) | "bounds","west":..,"east":..,"south":..,"north":..}}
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


def alt_text(z):
    return f"{round(z / 10) * 10:.0f}m"


def place_labels(ax, trajs, mode, span_h):
    """1時間ごとの点に高度ラベルを置く場所を決める。mode=1 は、画面上で重なるものを省く（終点に近い順に優先）。
    戻り値は {(軌跡の番号, 終点から何時間前): (緯度, 経度, 高度)}"""
    cands = []
    for i, tr in enumerate(trajs):
        for r in tr["rec"]:
            hb = r["hours_before"]
            if abs(hb - round(hb)) < 1e-6 and hb <= span_h + 1e-6:
                cands.append((round(hb), i, r["lat"], r["lon"], r["z"]))
    cands.sort(key=lambda c: (c[0], c[1]))                    # 終点に近い（新しい）順
    placed, boxes = {}, []
    for kh, i, la, lo, z in cands:
        if mode == 2:
            placed[(i, kh)] = (la, lo, z)
            continue
        x, y = ax.transData.transform((lo, la))
        wpx, hpx = len(alt_text(z)) * 5.6 + 6, 11.0              # 文字7pt の大きさの目安（ピクセル）
        box = (x + 3, y + 2, x + 3 + wpx, y + 2 + hpx)
        if any(box[0] < b[2] and b[0] < box[2] and box[1] < b[3] and b[1] < box[3] for b in boxes):
            continue
        boxes.append(box)
        placed[(i, kh)] = (la, lo, z)
    return placed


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
    labels = int(prm.get("labels", 1))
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
    ex = prm.get("extent") or {"mode": "traj"}
    if ex.get("mode") == "bounds":                            # 指定した範囲（画面の「地図の表示範囲」など）
        ext = [float(ex["west"]), float(ex["east"]), float(ex["south"]), float(ex["north"])]
    elif ex.get("mode") == "domain":                          # 計算領域の全体（降水域の全体像を見るとき）
        dm = next((d for d in F.doms if d.name == ex.get("name")), None)
        if dm is None:
            raise SystemExit("その領域がありません: %s" % ex.get("name"))
        la_d, lo_d = np.asarray(dm.ds["XLAT"][0]), np.asarray(dm.ds["XLONG"][0])
        ext = [float(lo_d.min()) - 0.1, float(lo_d.max()) + 0.1, float(la_d.min()) - 0.1, float(la_d.max()) + 0.1]
    # 降水の格子（約2km。範囲が広いときは、格子数が増えすぎないよう粗くする）
    step = max(0.02, max(ext[1] - ext[0], ext[3] - ext[2]) / 700.0)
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
    placed = None                                             # 高度ラベルの場所（最初のコマで決めて、全コマで使う＝ちらつかない）
    import matplotlib.patheffects as pe
    halo = [pe.withStroke(linewidth=2.6, foreground="white")]
    for n in range(n_frames + hold):
        k = min(n, n_frames - 1)
        t = t_first + timedelta(minutes=step_min * k)
        hb = (end - t).total_seconds() / 3600.0               # 終点から何時間前か（0 が終点）
        fig = plt.figure(figsize=(w / 100, h / 100), dpi=100)
        ax = fig.add_axes([0.035, 0.09, 0.50, 0.82], projection=ccrs.PlateCarree())
        ax.set_extent(ext, crs=ccrs.PlateCarree())
        if labels and placed is None:
            ax.apply_aspect()
            placed = place_labels(ax, trajs, labels, span_h)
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
                xl, yl = np.interp(-hb, -hbs, lon), np.interp(-hb, -hbs, lat)
                ax.plot(xl, yl, "o", markersize=11, markerfacecolor=c, markeredgecolor="k",
                        markeredgewidth=1.8, zorder=7, transform=ccrs.PlateCarree())
                if labels:                                     # いまの位置の高度（太字。間引かない）
                    ax.annotate(alt_text(np.interp(-hb, -hbs, tr["arr"]["z"])), (xl, yl), xytext=(9, -13), textcoords="offset points",
                                fontsize=8.5, fontweight="bold", color=c, path_effects=halo, zorder=9)
        if labels:                                            # 通ってきた道の上の、1時間ごとの高度ラベル（間引いたもの）
            for (i, kh), (la_, lo_, z_) in placed.items():
                if kh >= hb - 1e-6 and abs(kh - hb) > 0.02:
                    ax.annotate(alt_text(z_), (lo_, la_), xytext=(4, 3), textcoords="offset points", fontsize=7,
                                color=colors[i % len(colors)], path_effects=halo, zorder=8)
        jst = t + timedelta(hours=9)
        ax.set_title(f"後方流跡線  {srcs[key]['label']}   {t:%Y-%m-%d %H:%M} UTC（{jst:%d日 %H:%M} JST）　終点の {hb:.1f} 時間前" if hb > 1e-6 else
                     f"後方流跡線  {srcs[key]['label']}   {t:%Y-%m-%d %H:%M} UTC（{jst:%d日 %H:%M} JST）　終点", fontsize=10)
        if win and R is not None:
            sm = plt.cm.ScalarMappable(norm=norm, cmap=cmap)
            cb = fig.colorbar(sm, cax=fig.add_axes([0.572, 0.22, 0.010, 0.46]), extend="max", ticks=lv)      # 凡例の場所は固定（地図の大きさが変わらない）
            cb.set_label(f"{win}時間降水量 [mm]", fontsize=8)
            cb.ax.tick_params(labelsize=7)
        elif win:
            ax.text(0.02, 0.02, "この時刻の降水データがありません", transform=ax.transAxes, fontsize=8, bbox=dict(fc="white", alpha=0.7))
        for r, (key_, lab) in enumerate((("z", "高度 [m]"), ("theta", "温位 [K]"), ("wat", "雲水＋雨水 [g/kg]"))):
            a = fig.add_axes([0.725, 0.70 - r * 0.30, 0.255, 0.2])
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
        if win:
            fig.text(0.035, 0.025, "降水は1時間ごとの出力。間の時刻は、前後の時刻の降水量を線形に混ぜている（本当の動きではない）", fontsize=7, color="#555")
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
