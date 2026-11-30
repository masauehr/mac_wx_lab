"""立体動画の画面（vol.html）用のAPI。server.py から呼ばれる。

- start(body): 動画づくり（webapp/volume.py）を、別プロセスで開始する。一度に1つだけ
- status(): 実行中のジョブの状態（進み具合・メッセージ・できた動画）
- cancel(): 実行中のジョブを中止する
- listing(): これまでに作った動画の一覧
作るファイルは webapp/custom_out/vol_<時刻>.mp4（と _preview.png、.json）。
読み込む WRF のファイルは、trajapi.options の一覧にあるものだけ（画面から渡された文字列でファイルを開かない）。
"""
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import trajapi

HERE = Path(__file__).resolve().parent
OUT = HERE / "custom_out"
SIZES = {"960x540", "1280x720", "1920x1080"}
_lock = threading.RLock()                 # start() の中から status() も呼ぶので、再入できるロック
_job = {"state": "idle"}
_proc = None


def _flt(v, lo, hi, name):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{name}が数値ではありません")
    if not (lo <= x <= hi):
        raise ValueError(f"{name}は {lo}〜{hi} にしてください")
    return x


def start(body):
    global _proc
    with _lock:
        if _job.get("state") == "running":
            raise RuntimeError("動画を作成中です。終わるか中止してから、もう一度実行してください")
        runs = {r["key"]: r for r in trajapi.options()["runs"]}
        run = runs.get(str(body.get("key", "")))
        if run is None:
            raise ValueError("その計算結果が見つかりません")
        dom = next((d for d in run["domains"] if d["name"] == body.get("dom")), None)
        if dom is None:
            raise ValueError("その領域がありません")
        src = trajapi._sources()[run["key"]]
        path = next(p for n, p in src["files"] if n == dom["name"])
        nt = len(dom["times"])
        try:
            k0, k1 = int(body["k0"]), int(body["k1"])
            sub = int(body.get("sub", 4))
        except (KeyError, TypeError, ValueError):
            raise ValueError("開始・終了の時刻と分割数を指定してください")
        if not (0 <= k0 < k1 < nt):
            raise ValueError("開始は終了より前の時刻にしてください")
        if not (1 <= sub <= 12):
            raise ValueError("1時間の分割数は 1〜12 にしてください")
        n_frames = (k1 - k0) * sub + 1
        if n_frames > 400:
            raise ValueError(f"コマ数が多すぎます（{n_frames}コマ。400コマまで）。範囲か分割数を減らしてください")
        exag = _flt(body.get("exag", 6), 1, 20, "高さの強調")
        ztop = _flt(body.get("ztop", 15), 3, 20, "描く高さの上限")
        elev = _flt(body.get("elev", 38), 5, 85, "見下ろし角")
        sweep = _flt(body.get("sweep", 0), 0, 360, "回り込む角度")
        az = _flt(body.get("az", 20), -360, 360, "カメラの方位")
        fps = int(_flt(body.get("fps", 10), 1, 30, "コマ数/秒"))
        th = [_flt(v, 0.001, 100, "しきい値") for v in (body.get("th") or [0.5, 1.0, 1.0, 5.0])]
        if len(th) != 4:
            raise ValueError("しきい値は4つ（雲水・氷・雨・強い雨）です")
        size = str(body.get("size", "1280x720"))
        if size not in SIZES:
            raise ValueError("画像の大きさが正しくありません")
        OUT.mkdir(exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        out = OUT / f"vol_{stamp}.mp4"
        tmp = OUT / f".vol_tmp_{stamp}"
        cmd = ["nice", "-n", "10", sys.executable, str(HERE / "volume.py"), "x", "--file", str(path), "--dom", dom["name"], "--k0", str(k0), "--k1", str(k1),
               "--sub", str(sub), "--exag", str(exag), "--ztop", str(ztop), "--th", ",".join(str(v) for v in th), "--elev", str(elev),
               "--sweep", str(sweep), "--az", str(az), "--fps", str(fps), "--size", size, "--tmp", str(tmp), "--out", str(out)]
        meta = dict(name=out.name, label=f"{run['label']}（{run['init']}）{dom['name']} {dom['dx'] / 1000:g}km　{dom['times'][k0][5:].replace('T', ' ')}〜{dom['times'][k1][5:].replace('T', ' ')}UTC",
                    key=run["key"], dom=dom["name"], k0=k0, k1=k1, sub=sub, exag=exag, ztop=ztop, th=th, elev=elev, sweep=sweep, az=az, fps=fps, size=size,
                    created=time.strftime("%Y-%m-%d %H:%M:%S"))
        return _launch(cmd, out, tmp, meta, n_frames)


def _launch(cmd, out, tmp, meta, n_frames, extra_tmp=None):
    """別プロセスで動画づくりを始める（_lock を持った状態で呼ぶ）"""
    global _proc
    _job.clear()
    _job.update(state="running", progress=0, total=n_frames, msg="開始しています…", meta=meta, started=time.time(), tmp=str(tmp),
                tmp_file=str(extra_tmp) if extra_tmp else "")
    _proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=str(HERE.parent), bufsize=0)
    threading.Thread(target=_watch, args=(_proc, out, cmd), daemon=True).start()
    return status()


def start_traj(body):
    """後方流跡線の動画（trajvideo.py）を始める。指定は /api/traj と同じ（key, end, points, zs, hours）に、window・step_min・fps・size を足したもの"""
    with _lock:
        if _job.get("state") == "running":
            raise RuntimeError("動画を作成中です。終わるか中止してから、もう一度実行してください")
        runs = {r["key"]: r for r in trajapi.options()["runs"]}
        run = runs.get(str(body.get("key", "")))
        if run is None:
            raise ValueError("その計算結果が見つかりません")
        end, pts, zs, hours, dt = trajapi.parse_body(body)
        try:
            win = int(body.get("window", 1))
            step_min = int(body.get("step_min", 10))
            fps = int(body.get("fps", 12))
        except (TypeError, ValueError):
            raise ValueError("降水の積算時間・コマの間隔・コマ数/秒が数値ではありません")
        if win not in (0, 1, 3, 6):
            raise ValueError("降水の積算時間は 0（なし）・1・3・6 時間にしてください")
        if step_min not in (5, 10, 15, 20, 30) or not (4 <= fps <= 30):
            raise ValueError("コマの間隔は 5・10・15・20・30 分、コマ数/秒は 4〜30 にしてください")
        size = str(body.get("size", "1280x720"))
        if size not in SIZES:
            raise ValueError("画像の大きさが正しくありません")
        try:
            labels = int(body.get("labels", 1))
        except (TypeError, ValueError):
            labels = -1
        if labels not in (0, 1, 2):
            raise ValueError("高度ラベルは 0（なし）・1（間引く）・2（全部）にしてください")
        ex = body.get("extent") or {"mode": "traj"}
        mode = ex.get("mode") if isinstance(ex, dict) else None
        if mode == "traj":
            extent = {"mode": "traj"}
        elif mode == "domain":
            if ex.get("name") not in [d["name"] for d in run["domains"]]:
                raise ValueError("表示範囲の領域がありません")
            extent = {"mode": "domain", "name": ex["name"]}
        elif mode == "bounds":
            west, east = _flt(ex.get("west"), -180, 360, "西端"), _flt(ex.get("east"), -180, 360, "東端")
            south, north = _flt(ex.get("south"), -90, 90, "南端"), _flt(ex.get("north"), -90, 90, "北端")
            if not (east - west >= 0.3 and north - south >= 0.3 and east - west <= 60 and north - south <= 60):
                raise ValueError("表示範囲は、東西・南北とも 0.3〜60 度にしてください")
            extent = {"mode": "bounds", "west": west, "east": east, "south": south, "north": north}
        else:
            raise ValueError("表示範囲の指定が正しくありません")
        n_frames = int(round(hours * 60 / step_min)) + 1 + int(fps * 1.5)
        if n_frames > 500:
            raise ValueError(f"コマ数が多すぎます（{n_frames}コマ。500コマまで）。さかのぼる時間を短くするか、コマの間隔を広げてください")
        OUT.mkdir(exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        out = OUT / f"vol_{stamp}.mp4"                     # 立体動画と同じ一覧に載せる（種類は meta の kind で区別）
        tmp = OUT / f".vol_tmp_{stamp}"
        prm = OUT / f".trajvid_{stamp}.json"
        prm.write_text(json.dumps(dict(key=run["key"], end=_iso_min(end), points=[list(p) for p in pts], zs=zs, hours=hours, dt=dt,
                                       window=win, step_min=step_min, fps=fps, size=size, labels=labels, extent=extent)))
        cmd = ["nice", "-n", "10", sys.executable, str(HERE / "trajvideo.py"), str(prm), str(out), str(tmp)]
        meta = dict(name=out.name, kind="traj",
                    label=f"流跡線　{run['label']}（{run['init']}）終点 {_iso_min(end).replace('T', ' ')}UTC・{hours:g}時間さかのぼる・{len(pts) * len(zs)}本",
                    key=run["key"], window=win, step_min=step_min, fps=fps, size=size, created=time.strftime("%Y-%m-%d %H:%M:%S"))
        return _launch(cmd, out, tmp, meta, n_frames, extra_tmp=prm)


_pv_lock = threading.Lock()


def preview(body):
    """視点のプレビュー（1コマだけ・小さい画像）を、同期で作って返す。動画づくりとは別に動く（同時に1枚だけ）。
    body: key, dom, k（出力の番号）, exag, ztop, th, elev, az"""
    runs = {r["key"]: r for r in trajapi.options()["runs"]}
    run = runs.get(str(body.get("key", "")))
    if run is None:
        raise ValueError("その計算結果が見つかりません")
    dom = next((d for d in run["domains"] if d["name"] == body.get("dom")), None)
    if dom is None:
        raise ValueError("その領域がありません")
    path = next(p for n, p in trajapi._sources()[run["key"]]["files"] if n == dom["name"])
    try:
        k = int(body["k"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("プレビューの時刻を指定してください")
    if not (0 <= k < len(dom["times"])):
        raise ValueError("プレビューの時刻が範囲外です")
    exag = _flt(body.get("exag", 6), 1, 20, "高さの強調")
    ztop = _flt(body.get("ztop", 15), 3, 20, "描く高さの上限")
    elev = _flt(body.get("elev", 38), 5, 85, "見下ろし角")
    az = _flt(body.get("az", 20), -360, 360, "カメラの方位")
    th = [_flt(v, 0.001, 100, "しきい値") for v in (body.get("th") or [0.5, 1.0, 1.0, 5.0])]
    if len(th) != 4:
        raise ValueError("しきい値は4つ（雲水・氷・雨・強い雨）です")
    if not _pv_lock.acquire(blocking=False):
        raise RuntimeError("プレビューを作成中です")
    try:
        OUT.mkdir(exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S") + "_%03d" % (int(time.time() * 1000) % 1000)
        png, tmp = OUT / f"vol_prev_{stamp}.png", OUT / f".vol_tmp_prev_{stamp}"
        cmd = ["nice", "-n", "10", sys.executable, str(HERE / "volume.py"), "x", "--file", str(path), "--dom", dom["name"], "--k0", str(k), "--k1", str(k),
               "--sub", "1", "--exag", str(exag), "--ztop", str(ztop), "--th", ",".join(str(v) for v in th), "--elev", str(elev), "--az", str(az),
               "--sweep", "0", "--size", "640x360", "--tmp", str(tmp), "--still", str(png), "--out", str(png)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120, cwd=str(HERE.parent))
        if r.returncode != 0 or not png.exists():
            lines = [x for x in re.split(r"[\r\n]+", (r.stderr or "") + (r.stdout or "")) if x.strip() and not re.fullmatch(r"\d+/\d+", x.strip())]
            _cleanup(str(tmp))
            raise OSError("プレビューを作れませんでした（終了コード %s）: %s" % (r.returncode, " / ".join(lines[-2:])[-300:]))
        for old in sorted(OUT.glob("vol_prev_*.png"))[:-6]:        # 古いプレビューは、直近6枚だけ残す
            old.unlink()
        return dict(url=f"/custom_out/{png.name}", k=k, time=dom["times"][k])
    finally:
        _pv_lock.release()


def _iso_min(dt):
    return dt.strftime("%Y-%m-%dT%H:%M")


def _watch(proc, out, cmd=None, attempt=1):
    """出力の「3/37」のような進み具合を読む。終わったら結果を記録する。
    プロセスがシグナルで異常終了（クラッシュ）したときは、1回だけ自動でやり直す（まれに起きる断続的な異常終了への対処）"""
    global _proc
    buf, last = b"", b""
    while True:
        chunk = proc.stdout.read(256)
        if not chunk:
            break
        buf += chunk
        m = re.findall(rb"(\d+)/(\d+)", buf[-200:])
        if m:
            with _lock:
                _job["progress"] = int(m[-1][0])
                _job["msg"] = f"描画中 {m[-1][0].decode()}/{m[-1][1].decode()} コマ"
        last = (last + chunk)[-600:]
    code = proc.wait()
    if code < 0 and cmd and attempt < 2:
        with _lock:
            again = _job.get("state") == "running"
            if again:
                _job.update(msg="プロセスが異常終了（シグナル %d）したので、もう一度実行します" % -code, progress=0)
                _proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=str(HERE.parent), bufsize=0)
                proc = _proc
        if again:
            return _watch(proc, out, cmd, attempt + 1)
    with _lock:
        if _job.get("state") == "cancelled":
            pass
        elif code == 0 and out.exists():
            meta = _job["meta"]
            (OUT / (out.stem + ".json")).write_text(json.dumps(meta, ensure_ascii=False))
            _job.update(state="done", progress=_job["total"], msg="完了", url=f"/custom_out/{out.name}", took=round(time.time() - _job["started"], 1))
        else:
            lines = [x for x in re.split(r"[\r\n]+", last.decode(errors="replace")) if x.strip() and not re.fullmatch(r"\d+/\d+", x.strip())]   # 進み具合の行は除く
            _job.update(state="error", msg=("失敗しました（終了コード %s）: " % code + " / ".join(lines[-3:])[-500:]) if lines else "失敗しました（終了コード %s）" % code)
        _cleanup(_job.get("tmp"))
        _rm_file(_job.get("tmp_file"))


def _rm_file(path):
    """動画づくりの指定JSON（自分が作った .trajvid_*.json）を消す"""
    if path:
        f = Path(path)
        if f.is_file() and f.name.startswith(".trajvid_") and f.parent == OUT:
            f.unlink()


def _cleanup(tmp):
    """一時ディレクトリのコマ画像を消す（自分が作ったものだけ）"""
    if not tmp:
        return
    d = Path(tmp)
    if d.is_dir() and d.name.startswith(".vol_tmp_") and d.parent == OUT:
        for f in d.glob("f*.png"):
            f.unlink()
        try:
            d.rmdir()
        except OSError:
            pass


def status():
    with _lock:
        j = {k: v for k, v in _job.items() if k not in ("tmp", "tmp_file")}
    if j.get("state") == "running":
        j["elapsed"] = round(time.time() - j["started"], 1)
    return j


def cancel():
    with _lock:
        if _job.get("state") != "running" or _proc is None:
            return False
        _job.update(state="cancelled", msg="中止しました")
        _proc.terminate()
    return True


def listing():
    import media
    pub = media.names()
    items = []
    for jf in sorted(OUT.glob("vol_*.json"), reverse=True)[:40]:
        try:
            m = json.loads(jf.read_text())
        except ValueError:
            continue
        if (OUT / m["name"]).exists():
            m["url"] = f"/custom_out/{m['name']}"
            m["preview"] = f"/custom_out/{m['name'][:-4]}_preview.png"
            m["published"] = m["name"][:-4] in pub
            items.append(m)
    return items
