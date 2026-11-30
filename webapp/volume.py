"""WRF の出力から、雨・雲水・氷の分布を立体（等値面）で描き、動画（mp4）にする（試作）。

使い方:
  python webapp/volume.py <実験の出力ディレクトリ> --dom d02 --out webapp/custom_out/volume_d02.mp4
  例: python webapp/volume.py runs/2026112606/wrfx/ok0327 --dom d02 --sub 6 --exag 6

描くもの:
  - 地形（陸は標高で色分け、海は青）。高さは --exag 倍に強調（水平300kmに対して高さ15kmは薄すぎるため）
  - 雲水 QCLOUD（白・半透明）、氷・雪・あられ QICE+QSNOW+QGRAUP（水色・半透明）、
    雨 QRAIN（青。強い雨は黄色）を、等値面で
  - 出力は1時間ごとなので、間は線形に混ぜて（--sub 個ずつ補間）動きをなめらかにしている（本当の動きではない）
  - カメラは、南東側から見下ろす位置から、動画の間にゆっくり回り込む
等値面は、画面の都合で文字は英数字（VTK の既定フォントが日本語に対応していないため）。
"""
import argparse
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import netCDF4 as nc
import numpy as np
import pyvista as pv

G = 9.80665
EPOCH = "%Y-%m-%d_%H:%M:%S"


def load(path, ztop):
    ds = nc.Dataset(path)
    dx = float(ds.DX)
    times = [datetime.strptime("".join(c.decode() for c in r), EPOCH) for r in ds["Times"][:]]
    ph = (np.asarray(ds["PH"][0]) + np.asarray(ds["PHB"][0])) / G
    z = 0.5 * (ph[:-1] + ph[1:])                              # 質量面の高度（初期フレームで固定）
    nk = int(np.argmax(z.mean(axis=(1, 2)) > ztop)) or z.shape[0]      # ztop より上は描かない
    return ds, dx, times, z[:nk], nk


def frame_fields(ds, k, nk):
    q = lambda v: np.asarray(ds[v][k, :nk], dtype=np.float32) * 1000.0      # g/kg
    return dict(qc=q("QCLOUD"), qr=q("QRAIN"), qi=q("QICE") + q("QSNOW") + q("QGRAUP"))


def surface_rgb(hgt, land):
    """陸は標高で緑→茶→白、海は青の色（0〜1）"""
    import matplotlib
    h = np.clip(hgt / 500.0, 0, 1)
    rgb = matplotlib.colormaps["terrain"](0.25 + 0.5 * h)[..., :3]
    sea = np.array([0.42, 0.60, 0.78])
    return np.where(land[..., None] > 0.5, rgb, sea)


def build_grid(z, dx, exag):
    nk, ny, nx = z.shape
    x = np.arange(nx) * dx / 1000.0
    y = np.arange(ny) * dx / 1000.0
    X, Y = np.meshgrid(x, y)                                  # (ny, nx)
    X3 = np.broadcast_to(X, z.shape)
    Y3 = np.broadcast_to(Y, z.shape)
    Z3 = z / 1000.0 * exag
    t = lambda a: np.ascontiguousarray(a.transpose(2, 1, 0))  # (k,j,i) → (i,j,k)
    return pv.StructuredGrid(t(X3), t(Y3), t(Z3)), (nx, ny, nk), (X, Y)


def contour(grid, name, arr, level):
    grid.point_data[name] = np.ascontiguousarray(arr.transpose(2, 1, 0)).ravel(order="F")
    try:
        m = grid.contour(isosurfaces=[level], scalars=name)
    except Exception:  # noqa: BLE001  等値面が無いとき
        return None
    return m if m.n_points else None


def draw_compass(png, az, el):
    """画像の左下に、方位（N・E）の目印を描く。カメラの方位 az・見下ろし角 el から、北と東が画面のどちらを向くかを計算する。
    カメラは、中心の真南（az=0）から北向きに見る位置を、東回りに az だけ回した所にある"""
    from PIL import Image, ImageDraw
    im = Image.open(png).convert("RGB")
    d = ImageDraw.Draw(im)
    W, H = im.size
    cx, cy, L = 62, H - 70, 38
    d.ellipse([cx - L - 8, cy - L - 8, cx + L + 8, cy + L + 8], fill=(255, 255, 255), outline=(90, 90, 90))
    for name, vx, vy, col in (("N", np.sin(az), np.cos(az) * np.sin(el), (200, 30, 30)), ("E", np.cos(az), -np.sin(az) * np.sin(el), (30, 30, 30))):
        n = np.hypot(vx, vy) or 1.0
        ex, ey = cx + L * vx / n * min(1.0, n * 1.6), cy - L * vy / n * min(1.0, n * 1.6)    # 画面の上が y 負
        d.line([cx, cy, ex, ey], fill=col, width=3)
        d.text((ex + (ex - cx) * 0.22 - 4, ey + (ey - cy) * 0.22 - 6), name, fill=col)
    im.save(png)


def render(path, out, dom, sub, exag, ztop, fps, size, sweep, th, elev, tmp_keep=False, k0=0, k1=None, tmp_dir=None, az0=20.0, still=None):
    ds, dx, times, z, nk = load(path, ztop * 1000.0)
    k_hi = len(times) - 1 if k1 is None else min(k1, len(times) - 1)
    times = times[k0:k_hi + 1]                               # 描く範囲の出力だけ
    nt = len(times)
    grid, (nx, ny, _), (X, Y) = build_grid(z, dx, exag)
    hgt = np.asarray(ds["HGT"][0], dtype=np.float32)
    land = np.asarray(ds["LANDMASK"][0])
    t2 = lambda a: np.ascontiguousarray(a.T[:, :, None])      # (ny,nx) → (nx,ny,1)
    surf = pv.StructuredGrid(t2(X), t2(Y), t2(hgt / 1000.0 * exag))
    surf.point_data["rgb"] = surface_rgb(hgt, land).reshape(-1, 3)      # (ny,nx,3) を、i が最も速く動く順に並べる
    fields = [frame_fields(ds, k, nk) for k in range(k0, k_hi + 1)]
    cx, cy, cz = X.mean(), Y.mean(), 4.0 * exag
    width = X.max()
    if tmp_dir:
        tmp = Path(tmp_dir)
        tmp.mkdir(parents=True, exist_ok=True)
    else:
        tmp = Path(tempfile.mkdtemp(prefix="volume_", dir=str(Path(out).parent)))
    n_frames = (nt - 1) * sub + 1
    pv.global_theme.font.family = "arial"
    for n in range(n_frames):
        k, s = divmod(n, sub)
        w = s / sub
        k2 = min(k + 1, nt - 1)
        F = {key: (1 - w) * fields[k][key] + w * fields[k2][key] for key in fields[k]}
        t = times[k] + (times[k2] - times[k]) * w if k2 != k else times[k]
        pl = pv.Plotter(off_screen=True, window_size=size)
        pl.set_background("#c9d3e3", top="#5f7fb3")
        pl.add_mesh(surf, scalars="rgb", rgb=True, smooth_shading=False, show_scalar_bar=False)
        for name, arr, level, color, op in (("qc", F["qc"], th[0], "white", 0.16), ("qi", F["qi"], th[1], "#a8e0ff", 0.18),
                                            ("qr", F["qr"], th[2], "#1f5fff", 0.45), ("qr2", F["qr"], th[3], "#ffb000", 0.9)):
            m = contour(grid, name if name != "qr2" else "qr", arr, level)
            if m is not None:
                pl.add_mesh(m, color=color, opacity=op, smooth_shading=True, show_scalar_bar=False)
        az = np.deg2rad(az0 + sweep * n / max(1, n_frames - 1))                # 方位 az0（0=真南から、90=真東から）。sweep が0なら固定
        el = np.deg2rad(elev)
        R = width * 1.55
        pl.camera.position = (cx + R * np.sin(az) * np.cos(el), cy - R * np.cos(az) * np.cos(el), cz + R * np.sin(el))
        pl.camera.focal_point = (cx, cy, cz * 0.55)
        pl.camera.up = (0, 0, 1)
        jst = t + timedelta(hours=9)
        pl.add_text(f"WRF {dom} ({dx / 1000:g} km)   {t:%Y-%m-%d %H:%M} UTC  ({jst:%d} {jst:%H:%M} JST)", position="upper_left", font_size=11, color="black")
        pl.add_text(f"white: cloud water   light blue: ice/snow/graupel   blue: rain   yellow: heavy rain   (height x{exag:g}, hourly output interpolated)",
                    position="lower_left", font_size=8, color="black")
        pl.screenshot(str(tmp / f"f{n:04d}.png"))
        draw_compass(tmp / f"f{n:04d}.png", az, el)
        pl.close()
        print(f"\r{n + 1}/{n_frames}", end="", flush=True)
        if still:                                              # プレビュー: 1コマだけ作って終わる（動画にしない）
            Path(still).write_bytes((tmp / f"f{n:04d}.png").read_bytes())
            break
    print()
    if still:
        for p in tmp.glob("*.png"):
            p.unlink()
        tmp.rmdir()
        return Path(still), Path(still)
    first = tmp / "f0000.png"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(fps), "-i", str(tmp / "f%04d.png"), "-pix_fmt", "yuv420p",
                    "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", str(out)], check=True)
    mid = tmp / f"f{n_frames // 2:04d}.png"
    keep = Path(str(out)[:-4] + "_preview.png")
    keep.write_bytes(mid.read_bytes())
    if not tmp_keep:
        for p in tmp.glob("*.png"):
            p.unlink()
        tmp.rmdir()
    return out, keep


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_dir", help="wrfout_dNN を含むディレクトリ（--file を使うときは無視）")
    ap.add_argument("--dom", default="d02")
    ap.add_argument("--sub", type=int, default=4, help="1時間を何分割するか（間を線形に補間）")
    ap.add_argument("--exag", type=float, default=6.0, help="高さの強調倍率")
    ap.add_argument("--ztop", type=float, default=15.0, help="描く高さの上限 [km]")
    ap.add_argument("--fps", type=int, default=8)
    ap.add_argument("--size", default="1280x720")
    ap.add_argument("--sweep", type=float, default=0.0, help="動画の間にカメラが回り込む角度 [度]（既定0＝東西南北を固定）")
    ap.add_argument("--az", type=float, default=20.0, help="カメラの方位 [度]（0=真南から北向き、90=真東から西向き。既定20＝南南東から）")
    ap.add_argument("--th", default="0.5,1.0,1.0,5.0", help="等値面のしきい値 [g/kg]: 雲水,氷,雨,強い雨")
    ap.add_argument("--elev", type=float, default=38.0, help="カメラの見下ろし角 [度]")
    ap.add_argument("--file", default="", help="wrfout ファイルを直接指定（対照の wrfout など）")
    ap.add_argument("--k0", type=int, default=0, help="描き始める出力の番号")
    ap.add_argument("--k1", type=int, default=None, help="描き終わる出力の番号（含む）")
    ap.add_argument("--tmp", default="", help="コマ画像の一時ディレクトリ")
    ap.add_argument("--still", default="", help="1コマだけ、この名前のPNGに保存して終わる（視点のプレビュー用）")
    ap.add_argument("--out", default="webapp/custom_out/volume.mp4")
    a = ap.parse_args()
    f = Path(a.file) if a.file else Path(a.run_dir) / f"wrfout_{a.dom}"
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    w, h = (int(v) for v in a.size.split("x"))
    out, prev = render(f, a.out, a.dom, a.sub, a.exag, a.ztop, a.fps, [w, h], a.sweep, [float(v) for v in a.th.split(",")], a.elev,
                      k0=a.k0, k1=a.k1, tmp_dir=a.tmp or None, az0=a.az, still=a.still or None)
    print("動画:", out, "\n静止画:", prev)


if __name__ == "__main__":
    main()
