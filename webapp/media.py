"""公開サイトのギャラリーに載せる、動画・図（後方流跡線・立体動画）の管理。server.py と publish_static.py から使う。

- 公開リスト: webapp/published_media.json（git には入れない）。ローカルで「公開に載せる」を選んだものだけが、次の
  「公開サイトへ反映」で載る。外すと、次の反映で消える。
- 対象（名前の形で区別）:
    vol_<日付>_<時刻>   動画（mp4）。立体動画（meta に kind が無い）と、後方流跡線の動画（kind="traj"）
    traj_<数字>         後方流跡線の図（PNG。流跡線の画面の「図(PNG)を作る」で作ったもの）
- どちらも、国土地理院のタイルを使わない（動画・図は、cartopy の海岸線・自前の陰影起伏・降水だけで描いている）。
"""
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "custom_out"
LIST = HERE / "published_media.json"
NAME = re.compile(r"(vol_\d{8}_\d{6}|traj_\d{9,12})")


def load():
    try:
        return json.loads(LIST.read_text())
    except Exception:  # noqa: BLE001
        return []


def names():
    return {x["name"] for x in load()}


def _meta(name):
    f = OUT / f"{name}.json"
    return json.loads(f.read_text()) if f.exists() else None


def _describe(name, meta):
    """(見出し, 注意書き)"""
    if name.startswith("traj_"):
        return meta.get("label", "後方流跡線の図"), "後方流跡線の図。地図・高度・温位・雲水＋雨水。出力が1時間ごとのため、時間補間の誤差があります。予報ではありません"
    if meta.get("kind") == "traj":
        win = int(meta.get("window", 0))
        rain = f"地上の{win}時間降水量を重ねています。" if win else ""
        return "後方流跡線の動画　" + meta["label"].replace("流跡線　", "", 1), \
            f"{rain}降水は1時間ごとの出力の間を線形に混ぜています（本当の動きではありません）。予報ではありません"
    return "立体動画（雨・雲水・氷の等値面）　" + meta["label"], \
        f"高さを{meta.get('exag', 6):g}倍に強調。1時間ごとの出力の間は線形に補間しています（雲の本当の動きではありません）。予報ではありません"


def set_published(name, on):
    if not NAME.fullmatch(name or ""):
        raise ValueError("不正な名前です")
    meta = _meta(name)
    media = OUT / (name + (".png" if name.startswith("traj_") else ".mp4"))
    if meta is None or not media.exists():
        raise ValueError("その動画・図が見つかりません（情報ファイルが無い古い図は、公開に載せられません）")
    items = [x for x in load() if x["name"] != name]
    if on:
        cap, note = _describe(name, meta)
        items.append({"name": name, "caption": cap, "note": note})
    LIST.write_text(json.dumps(items, ensure_ascii=False, indent=1))
    return items


def site_items():
    """公開リストのうち、ファイルが残っているもの。[{name, type('video'|'image'), src, poster, caption, note}]"""
    out = []
    for x in load():
        name = x["name"]
        if name.startswith("traj_"):
            src, poster, typ = OUT / f"{name}.png", None, "image"
        else:
            src, poster, typ = OUT / f"{name}.mp4", OUT / f"{name}_preview.png", "video"
        if src.exists():
            out.append(dict(name=name, type=typ, src=src, poster=poster if poster and poster.exists() else None, caption=x["caption"], note=x.get("note", "")))
    return out


def local_items():
    """ローカルの /api/gallery 用（画面から読める URL つき）"""
    out = []
    for it in site_items():
        d = {"type": it["type"], "file": f"/custom_out/{it['src'].name}", "caption": it["caption"], "note": it["note"], "kind": "media", "id": it["name"]}
        if it["poster"]:
            d["poster"] = f"/custom_out/{it['poster'].name}"
        out.append(d)
    return out


def delete(name):
    """ローカルの動画・図のファイル（mp4/png・情報ファイル・静止画）を消す。公開リストに入っているものは消さない
    （先に「公開から外す」をして、公開サイトからも外すため）。自分が作った vol_*／traj_* だけが対象"""
    if not NAME.fullmatch(name or ""):
        raise ValueError("不正な名前です")
    if name in names():
        raise ValueError("公開中です。先に「公開から外す」を押してください（公開サイトからも外れます）")
    files = [OUT / f"{name}.mp4", OUT / f"{name}.png", OUT / f"{name}.json", OUT / f"{name}_preview.png"]
    found = [f for f in files if f.exists()]
    if not found:
        raise ValueError("その動画・図が見つかりません")
    for f in found:
        f.unlink()
    return [f.name for f in found]
