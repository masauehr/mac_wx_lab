"""通常版の天気図に、流跡線などを重ねるためのAPI。server.py から呼ばれる。

proj_points(body): 緯度経度の点を、通常版の天気図画像（950×760）の画素座標へ変換する。
  画像は nwpcharts の make_projection で決まる投影・範囲で描かれ、地図は MAP_RECT の位置に置かれる。
  それと同じ計算を、サーバー側（cartopy）で行う。
"""
import re
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
_lock = threading.Lock()


def proj_points(body):
    import numpy as np
    init = str(body.get("init", ""))
    if not re.fullmatch(r"\d{10}", init) or not ((HERE / "output" / init).is_dir() or (ROOT / "runs" / init).is_dir()):
        raise ValueError("その初期時刻の結果が見つかりません")
    region = str(body.get("region", ""))
    try:
        pts = np.asarray(body["points"], dtype=float)
    except (KeyError, TypeError, ValueError):
        raise ValueError("points は [緯度, 経度] の並びで指定してください")
    if pts.ndim != 2 or pts.shape[1] != 2 or not (1 <= len(pts) <= 6000):
        raise ValueError("点は 1〜6000 個にしてください")
    with _lock:
        import render as R                       # 図を作るときと同じ地域の定義（実験の領域も登録される）
        nc = R.nc
        R.register_regions(init)
        if region not in nc.REGIONS:
            raise ValueError("その地域がありません")
        proj, (x0, x1, y0, y1) = nc.make_projection(region)
        xy = proj.transform_points(nc.PC, pts[:, 1], pts[:, 0])
        W, H = nc.FIG_W * nc.DPI, nc.FIG_H * nc.DPI
        rx, ry, rw, rh = nc.MAP_RECT
        px = (rx + (xy[:, 0] - x0) / (x1 - x0) * rw) * W
        py = (1.0 - (ry + (xy[:, 1] - y0) / (y1 - y0) * rh)) * H
    out = [[round(float(a), 1), round(float(b), 1)] if np.isfinite(a) and np.isfinite(b) else None for a, b in zip(px, py)]
    return dict(xy=out, size=[W, H])
