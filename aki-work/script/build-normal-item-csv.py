#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
normal-item_新品登録用.csv から 楽天 RMS 商品登録用データ（normal-item / shopList）を生成する。

並び順（バリエーション1選択肢定義・SKU行）は、カラーバリエーション画像の掲載順に従う。
spec の colors をその順に並べて渡すこと（画面ではカラー行の ↑↓ / ドラッグで並べ替え）。

使い方（CLI）:
  python3 script/build-normal-item-csv.py --input items/normal-item_新品登録用.csv \
      --dir items/商品ディレクトリ一覧.xlsx --out-normal /tmp/normal.csv --out-shoplist /tmp/shop.csv
"""
from __future__ import annotations

import argparse
import csv
import io
import sys
from collections import OrderedDict
from datetime import date, timedelta
from pathlib import Path

# ---------------------------------------------------------------- カラー表
# 日本語カラー -> (画像名, 系統, 英語コード)  ※items/カラー表_SHOP.jpg 準拠
COLOR_TABLE = {
    "ホワイト": ("white1", "ホワイト系", "white"),
    "オフホワイト": ("white2", "ホワイト系", "offwhite"),
    "アイボリー": ("white3", "ホワイト系", "ivory"),
    "ナチュラル": ("white4", "ホワイト系", "natural"),
    "パール": ("white5", "ホワイト系", "pearl"),
    "ホワイト系": ("white99", "ホワイト系", "white99"),
    "ブラック": ("black1", "ブラック系", "black"),
    "ブラック系": ("black2", "ブラック系", "black99"),
    "グレー": ("gray1", "グレー系", "gray"),
    "ライトグレー": ("gray2", "グレー系", "lgray"),
    "ダークグレー": ("gray3", "グレー系", "dgray"),
    "チャコールグレー": ("gray4", "グレー系", "charcoal"),
    "ガンメタ": ("gray5", "グレー系", "gunmetal"),
    "グレージュ": ("gray6", "グレー系", "grege"),
    "グレー系": ("gray99", "グレー系", "gray99"),
    "ブラウン": ("brown1", "ブラウン系", "brown"),
    "ライトブラウン": ("brown2", "ブラウン系", "lbrown"),
    "ダークブラウン": ("brown3", "ブラウン系", "dbrown"),
    "ショコラブラウン": ("brown4", "ブラウン系", "chocolat"),
    "キャメル": ("brown5", "ブラウン系", "camel"),
    "キャラメル": ("brown6", "ブラウン系", "caramel"),
    "モカ": ("brown7", "ブラウン系", "mocha"),
    "モカブラウン": ("brown8", "ブラウン系", "mochabrown"),
    "ブロンズ": ("brown9", "ブラウン系", "bronze"),
    "ダークブロンズ": ("brown10", "ブラウン系", "dbronze"),
    "ダークオークル": ("brown11", "ブラウン系", "docre"),
    "コーヒー": ("brown12", "ブラウン系", "coffee"),
    "マルーン": ("brown13", "ブラウン系", "maroon"),
    "ブラウン系": ("brown99", "ブラウン系", "brown99"),
    "ベージュ": ("beige1", "ベージュ系", "beige"),
    "ライトベージュ": ("beige2", "ベージュ系", "lbeige"),
    "モカベージュ": ("beige3", "ベージュ系", "mochabeige"),
    "クリーム": ("beige4", "ベージュ系", "cream"),
    "オートミール": ("beige5", "ベージュ系", "oatmeal"),
    "エクリュ": ("beige6", "ベージュ系", "ecru"),
    "ベージュ系": ("beige99", "ベージュ系", "beige99"),
    "イエロー": ("yellow1", "イエロー系", "yellow"),
    "ライトイエロー": ("yellow2", "イエロー系", "lyellow"),
    "マスタード": ("yellow3", "イエロー系", "mustard"),
    "レモンイエロー": ("yellow4", "イエロー系", "lemon"),
    "ネオンイエロー": ("yellow5", "イエロー系", "neonyellow"),
    "ダークイエロー": ("yellow6", "イエロー系", "dyellow"),
    "イエロー系": ("yellow99", "イエロー系", "yellow99"),
    "ブルー": ("blue1", "ブルー系", "blue"),
    "ライトブルー": ("blue2", "ブルー系", "lblue"),
    "ダークブルー": ("blue3", "ブルー系", "dblue"),
    "スカイブルー": ("blue4", "ブルー系", "skyblue"),
    "ロイヤルブルー": ("blue5", "ブルー系", "royalblue"),
    "ネイビー": ("blue6", "ブルー系", "navy"),
    "ネイビーブルー": ("blue7", "ブルー系", "navyblue"),
    "サックスブルー": ("blue8", "ブルー系", "saxblue"),
    "ターコイズ": ("blue9", "ブルー系", "turquoise"),
    "コバルトブルー": ("blue10", "ブルー系", "cobalt"),
    "トルコブルー": ("blue11", "ブルー系", "turkblue"),
    "インディゴブルー": ("blue12", "ブルー系", "indigo"),
    "ダークインディゴブルー": ("blue13", "ブルー系", "dindigo"),
    "ユーズド": ("blue14", "ブルー系", "used"),
    "ブリーチ": ("blue15", "ブルー系", "bleach"),
    "ライトブリーチ": ("blue16", "ブルー系", "lbleach"),
    "スパーブリーチ": ("blue17", "ブルー系", "superbleach"),
    "ダークネイビー": ("blue18", "ブルー系", "dnavy"),
    "ブルー系": ("blue99", "ブルー系", "blue99"),
    "グリーン": ("green1", "グリーン系", "green"),
    "ライトグリーン": ("green2", "グリーン系", "lgreen"),
    "ダークグリーン": ("green3", "グリーン系", "dgreen"),
    "ミント": ("green4", "グリーン系", "mint"),
    "エメラルドグリーン": ("green5", "グリーン系", "emerald"),
    "オリーブ": ("green6", "グリーン系", "olive"),
    "カーキ": ("green7", "グリーン系", "khaki"),
    "ダークカーキ": ("green8", "グリーン系", "dkhaki"),
    "グリーンブルー": ("green9", "グリーン系", "greenblue"),
    "ライムグリーン": ("green10", "グリーン系", "lime"),
    "ブルーグリーン": ("green11", "グリーン系", "bluegreen"),
    "モスグリーン": ("green12", "グリーン系", "mossgreen"),
    "グリーン系": ("green99", "グリーン系", "green99"),
    "パープル": ("purple1", "パープル系", "purple"),
    "ライトパープル": ("purple2", "パープル系", "lpurple"),
    "ダークパープル": ("purple3", "パープル系", "dpurple"),
    "ラベンダー": ("purple4", "パープル系", "lavender"),
    "バイオレット": ("purple5", "パープル系", "violet"),
    "ディープパープル": ("purple6", "パープル系", "deeppurple"),
    "パープルピンク": ("purple7", "パープル系", "purplepink"),
    "アメジスト": ("purple8", "パープル系", "amethyst"),
    "ピンクパープル": ("purple9", "パープル系", "pinkpurple"),
    "パープル系": ("purple99", "パープル系", "purple99"),
    "ピンク": ("pink1", "ピンク系", "pink"),
    "ライトピンク": ("pink2", "ピンク系", "lpink"),
    "ベビーピンク": ("pink3", "ピンク系", "babypink"),
    "ピンクベージュ": ("pink4", "ピンク系", "pinkbeige"),
    "サーモンピンク": ("pink5", "ピンク系", "salmonpink"),
    "ショッキングピンク": ("pink6", "ピンク系", "shockingpink"),
    "シャンパン": ("pink7", "ピンク系", "champagne"),
    "パールピンク": ("pink8", "ピンク系", "pearlpink"),
    "サクラ": ("pink9", "ピンク系", "sakura"),
    "ピーチ": ("pink10", "ピンク系", "peach"),
    "ホットピンク": ("pink11", "ピンク系", "hotpink"),
    "ピンク系": ("pink99", "ピンク系", "pink99"),
    "レッド": ("red1", "レッド系", "red"),
    "ダークレッド": ("red2", "レッド系", "dred"),
    "ワインレッド": ("red3", "レッド系", "wine"),
    "ボルドー": ("red4", "レッド系", "bordeaux"),
    "バーガンディ": ("red5", "レッド系", "burgundy"),
    "エンジ": ("red6", "レッド系", "enji"),
    "ローズ": ("red7", "レッド系", "rose"),
    "茶色": ("red8", "レッド系", "brownish"),
    "紅色": ("red9", "レッド系", "crimson"),
    "レッド系": ("red99", "レッド系", "red99"),
    "オレンジ": ("orange1", "オレンジ系", "orange"),
    "ライトオレンジ": ("orange2", "オレンジ系", "lorange"),
    "アプリコット": ("orange3", "オレンジ系", "apricot"),
    "マンゴー": ("orange4", "オレンジ系", "mango"),
    "カボチャ": ("orange5", "オレンジ系", "pumpkin"),
    "テラコッタ": ("orange6", "オレンジ系", "terracotta"),
    "ネオンオレンジ": ("orange7", "オレンジ系", "neonorange"),
    "ダークオレンジ": ("orange8", "オレンジ系", "dorange"),
    "オレンジ系": ("orange99", "オレンジ系", "orange99"),
    "シルバー": ("silver1", "シルバー系", "silver"),
    "シルバー系": ("silver99", "シルバー系", "silver99"),
    "ゴールド": ("gold1", "ゴールド系", "gold"),
    "ピンクゴールド": ("gold2", "ゴールド系", "pinkgold"),
    "ゴールド系": ("gold99", "ゴールド系", "gold99"),
    "その他": ("other1", "その他", "other"),
}

# 揺れ吸収（カラー表に無い色名はキーワードで系統を推定）
COLOR_KEYWORDS = [
    ("ベージュ", ("brown", "ブラウン系")), ("ブラウン", ("brown", "ブラウン系")),
    ("ブラック", ("black", "ブラック系")), ("黒", ("black", "ブラック系")),
    ("ホワイト", ("white", "ホワイト系")), ("白", ("white", "ホワイト系")),
    ("グレー", ("gray", "グレー系")), ("グレイ", ("gray", "グレー系")),
    ("ネイビー", ("blue", "ブルー系")), ("ブルー", ("blue", "ブルー系")),
    ("ピンク", ("pink", "ピンク系")), ("レッド", ("red", "レッド系")),
    ("ワイン", ("red", "レッド系")), ("グリーン", ("green", "グリーン系")),
    ("カーキ", ("green", "グリーン系")), ("オリーブ", ("green", "グリーン系")),
    ("パープル", ("purple", "パープル系")), ("ラベンダー", ("purple", "パープル系")),
    ("イエロー", ("yellow", "イエロー系")), ("オレンジ", ("orange", "オレンジ系")),
    ("シルバー", ("silver", "シルバー系")), ("ゴールド", ("gold", "ゴールド系")),
]

SIZES_ALIAS = {"XL": "LL", "XXL": "3L", "XXXL": "4L"}
# 商品属性（値）6 の表記（元のCSVに合わせる）
SIZE_ATTR_ALIAS = {"FREE": "フリー", "F": "フリー"}

# ---------------------------------------------------------------- CSV I/O
def read_csv_bytes(raw: bytes):
    for enc in ("utf-8-sig", "cp932", "utf-8"):
        try:
            text = raw.decode(enc)
            return list(csv.reader(io.StringIO(text))), enc
        except UnicodeDecodeError:
            continue
    raise ValueError("CSVの文字コードを判別できませんでした")


def write_csv_bytes(rows, encoding="cp932") -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n", quoting=csv.QUOTE_ALL)
    w.writerows(rows)
    return buf.getvalue().encode(encoding, errors="replace")


def col_letter(i: int) -> str:
    s, i = "", i + 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def col_index(letter: str) -> int:
    n = 0
    for ch in letter.upper():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


# ---------------------------------------------------------------- ディレクトリ一覧
def load_directory_index(raw: bytes, filename: str):
    """商品ディレクトリ一覧（xlsx / csv）→ [{l1, l2, name, id}]"""
    if filename.lower().endswith((".xlsx", ".xlsm")):
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
        ws = wb.worksheets[0]
        rows = [[("" if c is None else str(c).strip()) for c in r]
                for r in ws.iter_rows(values_only=True)]
    else:
        rows, _ = read_csv_bytes(raw)
        rows = [[c.strip() for c in r] for r in rows]

    out = []
    for r in rows[1:]:
        if len(r) < 4:
            continue
        l1, l2, name, gid = r[0], r[1], r[2], r[3]
        if not gid.isdigit():
            continue
        out.append({"l1": l1, "l2": l2.rstrip(">").strip(), "name": name, "id": gid})
    return out


def match_genre(keyword: str, index):
    """キャッチコピー等からジャンルIDを推定（完全一致 → 部分一致）"""
    if not keyword:
        return None
    kw = keyword.strip()
    exact = [x for x in index if x["name"] == kw]
    if exact:
        return {"match": exact[0], "candidates": exact, "how": "完全一致"}
    partial = [x for x in index if kw in x["name"] or x["name"] in kw]
    if partial:
        return {"match": partial[0], "candidates": partial[:20], "how": "部分一致"}
    return {"match": None, "candidates": [], "how": "該当なし"}


# ---------------------------------------------------------------- カラー
MODIFIER_PREFIX = [("ライト", "l"), ("ダーク", "d"), ("杢", "h"), ("ディープ", "deep")]


def _modifier_code(key):
    for mod, pre in MODIFIER_PREFIX:
        if key.startswith(mod) and len(key) > len(mod):
            base = key[len(mod):]
            if base in COLOR_TABLE:
                return pre + COLOR_TABLE[base][2]
    return None


def color_info(name: str):
    """カラー名 → カラー表の情報（画像名 / 系統 / 代表カラー / コード）"""
    key = (name or "").strip()
    if key in COLOR_TABLE:
        f, sysname, code = COLOR_TABLE[key]
        return {"name": key, "image": f, "system": sysname,
                "rep_color": sysname.replace("系", ""), "code": code, "exact": True}
    mod = _modifier_code(key)
    if mod:
        base = key
        for m_, _pre in MODIFIER_PREFIX:
            if key.startswith(m_):
                base = key[len(m_):]
                break
        f, sysname, _c = COLOR_TABLE[base]
        return {"name": key, "image": f, "system": sysname,
                "rep_color": sysname.replace("系", ""), "code": mod, "exact": False}
    for kw, (code, sysname) in COLOR_KEYWORDS:
        if kw in key:
            f = COLOR_TABLE.get(sysname, ("other1", sysname, code))[0]
            return {"name": key, "image": f, "system": sysname,
                    "rep_color": sysname.replace("系", ""), "code": key.lower() or code,
                    "exact": False}
    return {"name": key, "image": "other1", "system": "その他", "rep_color": "その他",
            "code": "other", "exact": False}


# ---------------------------------------------------------------- 画像選定
def _dedupe(seq):
    seen, out = set(), []
    for x in seq:
        if x in seen:
            continue
        seen.add(x)
        out.append(x)
    return out


def _spread(groups, total):
    """各グループから均等に total 枚を選ぶ（先頭から順に配分）"""
    groups = [g for g in groups if g]
    if total <= 0 or not groups:
        return []
    n = len(groups)
    base, rem = divmod(total, n)
    pick = []
    for i, g in enumerate(groups):
        k = base + (1 if i < rem else 0)
        pick.extend(g[:k])
    # 足りない場合は残りから補充
    if len(pick) < total:
        for g in groups:
            for x in g:
                if x not in pick:
                    pick.append(x)
                    if len(pick) >= total:
                        break
            if len(pick) >= total:
                break
    return pick[:total]


def select_images(image_map, colors):
    """PC/SP/商品画像 の選定ルールを適用"""
    main = image_map.get("main")
    tail = [image_map.get("all"), image_map.get("colorvar")]
    detail = image_map.get("detail") or []
    size = image_map.get("size")
    color_groups = [c.get("images") or [] for c in colors]

    # 各色画像（SKU画像と重複する番号は除外）
    cleaned = []
    for c in colors:
        imgs = [x for x in (c.get("images") or []) if x]
        cleaned.append(_dedupe(imgs))
    color_groups = cleaned

    # SP用（14枚）: 各色 + 全色比較 + カラーバリエーション + 詳細
    all_c, colorvar = (tail + [None, None])[:2]
    tail_items = _dedupe([x for x in [all_c] + list(detail) + [colorvar] if x])
    sp_budget = max(0, 14 - len(tail_items))
    sp_color = _spread(color_groups, sp_budget)
    # スマートフォン用の並びは画像番号の昇順にする（選ぶ枚数はそのまま）
    sp = sorted(_dedupe(sp_color + tail_items)[:14], key=int)

    # 商品画像（最大20枚）: メイン + 各色 + 全色比較 + カラバリ + 詳細 + サイズ
    head = [main] if main else []
    fixed = _dedupe(head + tail_items + ([size] if size else []))
    budget = max(0, 20 - len(fixed))
    color_pick = _spread(color_groups, budget)
    item_images = _dedupe(head + color_pick + tail_items + ([size] if size else []))
    if len(item_images) > 20:
        keep = _dedupe(head + tail_items + ([size] if size else []))
        rest = [x for x in item_images if x not in keep]
        item_images = _dedupe(keep + rest[: max(0, 20 - len(keep))])[:20]
    # 商品画像パス1〜20 も画像番号の昇順で並べる（選ぶ20枚はそのまま）
    item_images = sorted(item_images, key=int)

    return {"sp": sp, "item": item_images, "fixed": fixed}


# ---------------------------------------------------------------- 生成
def gallery_html(base_url: str, numbers) -> str:
    lines = ["<p>"]
    for n in numbers:
        lines.append('<img src="%s/%s.jpg" width="100%%">' % (base_url.rstrip("/"), n))
    lines.append("</p>")
    return "\n".join(lines)


def normalize_size(size: str) -> str:
    s = (size or "").strip()
    if not s:
        return s
    return SIZES_ALIAS.get(s.upper(), s)


def build(spec):
    """
    spec:
      header, item_row, source_rows, base_path, image_url, images{...},
      colors[{name,images,code?}], sizes, price, genre_id, material, jan, reserve, arrival, item_no

    source_rows（新品登録用.csv のデータ行）がある場合、ツールが変更する項目以外は
    元の値（商品オプション行・SKUの属性など）をそのまま引き継ぐ。
    戻り値: {"normal": {...}, "shoplist": {...}, "warnings": [...], "summary": {...}}
    """
    header = list(spec["header"])
    idx = {h: i for i, h in enumerate(header)}
    warnings = []

    def put(row, name, value):
        if name in idx:
            row[idx[name]] = value
        else:
            warnings.append("列がありません: %s" % name)

    def get(row, name):
        i = idx.get(name)
        if i is None or i >= len(row):
            return ""
        return str(row[i])

    # 元のデータ行（商品行を除く）から、オプション行とSKU行を取り出す
    source_rows = []
    for r in spec.get("source_rows") or []:
        source_rows.append(list(r) + [""] * (len(header) - len(r)))

    option_rows = []
    sku_source = {}
    for r in source_rows[1:]:
        if not get(r, "SKU管理番号").strip():
            if any(str(x).strip() for x in r):
                option_rows.append(r)
            continue
        c1 = get(r, "バリエーション項目選択肢1").strip()
        c2 = get(r, "バリエーション項目選択肢2").strip()
        if not c1:
            continue
        sku_source.setdefault((c1, c2), r)
        sku_source.setdefault((c1, ""), r)

    item = list(spec["item_row"]) + [""] * (len(header) - len(spec["item_row"]))
    item_no = spec.get("item_no") or item[idx["商品管理番号（商品URL）"]]
    base_path = spec["base_path"].rstrip("/")
    image_url = spec["image_url"].rstrip("/")
    images = spec["images"]
    sel = select_images(images, spec["colors"])

    # --- 商品レベル（計算できた項目だけ上書きし、それ以外は元の値を残す）
    if spec.get("genre_id"):
        put(item, "ジャンルID", str(spec["genre_id"]))
    all_numbers = [int(x) for x in images.get("all_numbers") or []]
    if all_numbers:
        put(item, "PC用販売説明文", gallery_html(image_url + base_path, all_numbers))

    sp_numbers = sel["sp"]
    if sp_numbers:
        put(item, "スマートフォン用商品説明文", gallery_html(image_url + base_path, sp_numbers))

    for i in range(1, 21):
        n = sel["item"][i - 1] if len(sel["item"]) >= i else ""
        put(item, "商品画像タイプ%d" % i, "CABINET" if n != "" else "")
        put(item, "商品画像パス%d" % i, "%s/%s.jpg" % (base_path, n) if n != "" else "")

    white = images.get("white")
    put(item, "白背景画像タイプ", "CABINET" if white else "")
    put(item, "白背景画像パス", "%s/%s.jpg" % (base_path, white) if white else "")

    # バリエーション定義
    colors = spec["colors"]
    sizes = [normalize_size(s) for s in spec.get("sizes") or ["FREE"]]
    color_names = [c["name"] for c in colors]

    if str(spec.get("jan") or "").strip():
        put(item, "商品属性（項目）7", get(item, "商品属性（項目）7") or "JANコード")
        put(item, "商品属性（値）7", str(spec["jan"]).strip())

    put(item, "バリエーション項目キー定義", "カラー|サイズ")
    put(item, "バリエーション項目名定義", "カラー|サイズ")
    put(item, "バリエーション1選択肢定義", "|".join(color_names))
    put(item, "バリエーション2選択肢定義", "|".join(sizes))

    # --- SKU 行
    for c in colors:
        ci = color_info(c["name"])
        if not ci["exact"]:
            warnings.append("カラー表に無い色: %s（SKU画像を %s.jpg で仮定）"
                            % (c["name"], (c.get("skuImage") or ci["image"]).replace(".jpg", "")))
    rows = [item] + [list(r) for r in option_rows]
    price = str(spec.get("price") or "").strip()
    material = (spec.get("material") or "").strip()
    for c in colors:
        info = color_info(c["name"])
        code = c.get("code") or info["code"]
        for size in sizes:
            # 元のCSVのSKU行をベースにする（変更しない項目はそのまま残す）
            src = sku_source.get((c["name"], size)) or sku_source.get((c["name"], ""))
            row = list(src) if src else [""] * len(header)
            row += [""] * (len(header) - len(row))
            put(row, "商品管理番号（商品URL）", item_no)
            put(row, "SKU管理番号", ("%s-%s-%s" % (item_no.upper(), code, size)))
            put(row, "バリエーション項目選択肢1", c["name"])
            put(row, "バリエーション項目選択肢2", size)
            if price:
                put(row, "販売価格", price)
                put(row, "表示価格", price)
            if not src:
                put(row, "在庫数", "0")
            put(row, "SKU画像タイプ", "CABINET")
            sku_file = str(c.get("skuImage") or c.get("sku_image") or (info["image"] + ".jpg"))
            if not sku_file.lower().endswith((".jpg", ".jpeg", ".png")):
                sku_file += ".jpg"
            put(row, "SKU画像パス", "%s/%s" % (base_path, sku_file))
            # カラー（項目1）
            put(row, "商品属性（項目）1", get(row, "商品属性（項目）1").strip() or "カラー")
            put(row, "商品属性（値）1", c["name"])
            # 代表カラー（項目5）
            put(row, "商品属性（項目）5", get(row, "商品属性（項目）5").strip() or "代表カラー")
            put(row, "商品属性（値）5", info["rep_color"])
            # サイズ（項目6）
            put(row, "商品属性（項目）6", get(row, "商品属性（項目）6").strip() or "サイズ（S/M/L）")
            put(row, "商品属性（値）6", SIZE_ATTR_ALIAS.get(size.upper(), size))
            # 素材（項目4）：入力がある時だけ上書き、無ければ元の値のまま
            if material:
                put(row, "商品属性（項目）4", get(row, "商品属性（項目）4").strip() or "素材（生地・毛糸）")
                put(row, "商品属性（値）4", material)
            rows.append(row)

    # --- shopList
    blank_cols = ["PC用商品説明文", "スマートフォン用商品説明文", "PC用販売説明文",
                  "白背景画像タイプ", "白背景画像パス", "SKU画像タイプ", "SKU画像パス",
                  "SKU画像名（ALT）"]
    for i in range(1, 21):
        blank_cols += ["商品画像タイプ%d" % i, "商品画像パス%d" % i, "商品画像名（ALT）%d" % i]

    shop_header = list(header)
    shop_rows = []
    for n, src in enumerate(rows):
        # オプション確認行（SKUが空の行）を削除（先頭の商品行は残す）
        if n > 0 and not src[idx["SKU管理番号"]].strip():
            continue
        r = list(src)
        for c in blank_cols:
            if c in idx:
                r[idx[c]] = ""
        shop_rows.append(r)

    # FI〜FL: 予約販売 / 予約商品入荷時期 / JANコード / CROOZ用カラー
    # テンプレートによって列位置が違うため、ヘッダー名で探す。
    # 見つからない列には書き込まない（商品属性などの別項目を壊さないため）。
    def shop_col(*names):
        for name in names:
            if name in idx:
                return idx[name]
        for name in names:
            for label, i in idx.items():
                if name in label:
                    return i
        return None

    fi = shop_col("予約販売")
    fj = shop_col("予約商品入荷時期")
    fk = shop_col("JANコード")
    fl = shop_col("CROOZ用カラー")
    jan_src = idx.get("商品属性（値）7")

    def jan_value():
        return str(spec.get("jan") or (rows[0][jan_src] if jan_src is not None else ""))

    if all(x is None for x in (fi, fj, fk, fl)):
        warnings.append(
            "shopList: 予約販売・予約商品入荷時期・JANコード・CROOZ用カラーの列が無いため、FI〜FL は出力しません"
        )

    for n, r in enumerate(shop_rows):
        if n == 0:
            if fi is not None:
                r[fi] = str(spec.get("reserve") or "1")
            if fj is not None:
                r[fj] = str(spec.get("arrival") or "")
            if fk is not None:
                r[fk] = jan_value()
            if fl is not None:
                r[fl] = ""
        else:
            if fi is not None:
                r[fi] = ""
            if fj is not None:
                r[fj] = ""
            if fk is not None:
                r[fk] = jan_value()
            if fl is not None:
                r[fl] = r[idx["バリエーション項目選択肢1"]] if "バリエーション項目選択肢1" in idx else ""

    summary = {
        "item_no": item_no,
        "all_images": len(all_numbers),
        "item_images": len([x for x in sel["item"] if x != ""]),
        "sp_images": len(sp_numbers),
        "sku_rows": len(rows) - 1 - len(option_rows),
        "option_rows": len(option_rows),
        "colors": len(colors),
        "sizes": sizes,
        "item_images_list": sel["item"],
        "sp_images_list": sp_numbers,
        "rep_colors": [{"color": c["name"], **color_info(c["name"])} for c in colors],
    }
    return {"normal": {"header": header, "rows": rows},
            "shoplist": {"header": shop_header, "rows": shop_rows},
            "warnings": warnings, "summary": summary}


def auto_assign(count, ncolors):
    """
    画像枚数から役割を自動割り当て。
    末尾から固定順（全色比較 / 詳細 / カラーバリエーション / サイズ / 白背景）、
    2枚目〜を各色に均等割り、1枚目をメイン。
    """
    n = int(count or 0)
    out = {"main": 1 if n >= 1 else None, "all": None, "detail": [], "colorvar": None,
           "size": None, "white": None, "colors": [[] for _ in range(max(0, ncolors))]}
    if n < 6:
        return out
    out["white"] = n
    out["size"] = n - 1
    out["colorvar"] = n - 2
    out["detail"] = [n - 3]
    out["all"] = n - 4
    start, end = 2, n - 5
    if end >= start and ncolors:
        total = end - start + 1
        base, rem = divmod(total, ncolors)
        cur = start
        for i in range(ncolors):
            k = base + (1 if i < rem else 0)
            if k <= 0:
                continue
            out["colors"][i] = list(range(cur, cur + k))
            cur += k
    return out


def default_arrival(months=1, today=None) -> str:
    d = today or date.today()
    m = d.month + months
    y = d.year + (m - 1) // 12
    m = (m - 1) % 12 + 1
    return "%04d-%02d-01" % (y, m)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--dir", required=True)
    ap.add_argument("--out-normal", required=True)
    ap.add_argument("--out-shoplist", required=True)
    ap.add_argument("--genre", default="")
    ap.add_argument("--from", dest="n_from", type=int, default=1)
    ap.add_argument("--to", dest="n_to", type=int, default=49)
    ap.add_argument("--white", type=int, default=49)
    args = ap.parse_args()

    rows, _ = read_csv_bytes(Path(args.input).read_bytes())
    header, item_row = rows[0], rows[1]
    index = load_directory_index(Path(args.dir).read_bytes(), args.dir)
    catch = item_row[header.index("キャッチコピー")]
    g = match_genre(catch, index)
    print("ジャンル候補:", g["match"], g["how"])

    all_numbers = list(range(args.n_from, args.n_to + 1))
    colors = [{"name": n, "images": []} for n in
              item_row[header.index("バリエーション1選択肢定義")].split("|")]
    images = {"main": args.n_from, "all_numbers": all_numbers, "white": args.white}
    out = build({"header": header, "item_row": item_row, "source_rows": rows[1:],
                 "base_path": "/07985602/sa10179",
                 "image_url": "https://image.rakuten.co.jp/sljapan1/cabinet",
                 "images": images, "colors": colors, "sizes": ["FREE"],
                 "price": "4960", "genre_id": g["match"]["id"] if g["match"] else "",
                 "jan": "", "reserve": "1", "arrival": default_arrival()})
    Path(args.out_normal).write_bytes(
        write_csv_bytes([out["normal"]["header"]] + out["normal"]["rows"]))
    Path(args.out_shoplist).write_bytes(
        write_csv_bytes([out["shoplist"]["header"]] + out["shoplist"]["rows"]))
    print("summary:", out["summary"])
    print("warnings:", out["warnings"])


if __name__ == "__main__":
    main()
