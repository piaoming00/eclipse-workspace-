#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AKI（aki-select）商品紹介ブログを生成する。

  - メインページ：最上部にカテゴリーナビ（各カテゴリページを新しいタブで開く）
  - カテゴリページ：1カテゴリ10商品を表示（別HTMLファイル）
  - 商品名・価格は normal-item CSV、カテゴリは item-cat_aki.csv から取得
  - 画像は商品説明文に含まれる楽天画像URL（実在確認済み）

使い方:
  python3 script/build-aki-blog.py
  python3 script/build-aki-blog.py --per-category 10 --md items/2026-11/blog/aki-blog.md
"""

from __future__ import annotations

import argparse
import csv
import io
import re
import struct
import sys
import urllib.request
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_CSV = ROOT / "tools" / "item_name" / "normal-item_namefix-20261122-110256.csv"
DEFAULT_CAT = ROOT / "tools" / "category" / "item-cat_aki.csv"
DEFAULT_OUT = ROOT / "blog" / "2026" / "aki-blog.html"

SHOP = "aki-select"
UA = {"User-Agent": "Mozilla/5.0"}

# (表示名, カテゴリーURLのID, アンカー, 集計対象カテゴリ名（前方一致）)
CATEGORIES = [
    ("2026新作アイテム", "0000000002", "new", ["2026新作アイテム"]),
    ("トップス", "0000000005", "tops", ["トップス"]),
    ("ニット", "0000000028", "knit", ["トップス\\ニット・セーター"]),
    ("アウター", "0000000008", "outer", ["アウター"]),
    ("ワンピース", "0000000006", "onepiece", ["ワンピース"]),
    ("ボトムス", "0000000007", "bottoms", ["ボトムス"]),
    ("スカート", "0000000048", "skirt", ["ボトムス\\スカート"]),
    ("オフィスカジュアル", "0000000011", "office", ["オフィスカジュアル"]),
]

SEASON_KW = ["裏起毛", "ニット", "アウター", "コート", "ブルゾン", "ジャケット", "ファー",
             "ベロア", "チェック", "暖か", "あったか", "秋冬", "長袖", "マーメイド", "プリーツ"]

IMG_RE = re.compile(
    r"https?://image\.rakuten\.co\.jp/aki-select/cabinet/[^\"'\s<>]+?\.(?:jpg|jpeg|png|gif)", re.I
)
NAME_RE = re.compile(r"^【[^】]*】\s*(?P<body>.*)$")
PRICE_RE = re.compile(r"クーポンで(?P<price>[\d,]+)円")
OFF_RE = re.compile(r"(?P<off>\d+)%OFF")

FONT = "'Hiragino Kaku Gothic ProN','Hiragino Sans','Yu Gothic',Meiryo,sans-serif"
ACCENT = "#b5736a"
DARK = "#3d3836"
MUTED = "#6f6661"
FAINT = "#9a8f8a"
PAGE_BG = "#fbf6f4"


def read_csv_auto(path: Path) -> list[list[str]]:
    raw = path.read_bytes()
    encs = ("utf-8-sig",) if raw[:3] == b"\xef\xbb\xbf" else ("cp932", "utf-8-sig", "utf-8")
    for enc in encs:
        try:
            return list(csv.reader(io.StringIO(raw.decode(enc))))
        except UnicodeDecodeError:
            continue
    raise SystemExit(f"文字コードを判定できません: {path}")


def head_ok(url: str) -> bool:
    try:
        req = urllib.request.Request(url, headers=UA, method="HEAD")
        with urllib.request.urlopen(req, timeout=12) as r:
            return r.status == 200 and int(r.headers.get("Content-Length") or 0) > 1000
    except Exception:
        return False


def image_size(url: str) -> tuple[int, int] | None:
    """JPEGの幅・高さを取得（先頭64KBだけ読む）。"""
    try:
        req = urllib.request.Request(url, headers={**UA, "Range": "bytes=0-65535"})
        with urllib.request.urlopen(req, timeout=20) as r:
            d = r.read()
    except Exception:
        return None
    if not d.startswith(b"\xff\xd8"):
        return None
    i = 2
    while i < len(d) - 9:
        if d[i] != 0xFF:
            i += 1
            continue
        m = d[i + 1]
        if m in (0xC0, 0xC1, 0xC2):
            h, w = struct.unpack(">HH", d[i + 5:i + 9])
            return (w, h)
        if m in (0xD8, 0xD9) or 0xD0 <= m <= 0xD7:
            i += 2
            continue
        ln = struct.unpack(">H", d[i + 2:i + 4])[0]
        i += 2 + ln
    return None


def pick_image(code: str, desc: str) -> str | None:
    base = f"https://image.rakuten.co.jp/{SHOP}/cabinet/aki01/akipop/{code}/"
    cands = [base + n for n in
             (f"{code}_top.jpg", f"{code}_1.jpg", f"{code}.jpg", "4.jpg", "5.jpg", "1.jpg", "2.jpg")]
    cands += IMG_RE.findall(desc)
    seen, scored = set(), []
    for u in cands:
        if u in seen:
            continue
        seen.add(u)
        if not head_ok(u):
            continue
        size = image_size(u)
        if not size:
            scored.append((9.9, u))
            continue
        w, h = size
        if w < 500:
            continue
        ratio = w / h if h else 9.9
        # 正方形〜4:5（0.75〜1.05）を優先。極端に縦長のバナーは避ける
        penalty = 0.0 if 0.75 <= ratio <= 1.05 else abs(1 - ratio) * 3
        scored.append((penalty, u))
    if not scored:
        return None
    scored.sort(key=lambda x: x[0])
    return scored[0][1]


def esc(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
             .replace('"', "&quot;"))


def short_title(body: str, words: int = 3, limit: int = 22) -> str:
    body = re.sub(r"\s+", " ", body).strip()
    title = " ".join(body.split(" ")[:words])
    if len(title) > limit:
        title = title[:limit].rstrip() + "…"
    return title


def product_card(it: dict) -> str:
    off = (f'<span style="display:inline-block;margin-left:4px;padding:1px 6px;background:#f3e4e0;'
           f'font-size:10px;font-weight:700;color:{ACCENT};vertical-align:middle;">{it["off"]}%OFF</span>'
           if it["off"] else "")
    url = f"https://item.rakuten.co.jp/{SHOP}/{it['code']}/"
    return f'''      <td width="50%" valign="top" style="padding:5px;">
        <table width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#ffffff;">
        <tr><td>
          <a href="{url}" style="display:block;text-decoration:none;">
            <img src="{it['image']}" width="100%" alt="{esc(it['body'][:40])}" style="display:block;border:0;height:290px;object-fit:cover;">
          </a>
        </td></tr>
        <tr><td style="padding:10px 10px 12px;">
          <p style="margin:0;font-size:12px;line-height:1.6;color:{MUTED};">{esc(short_title(it['body']))}</p>
          <p style="margin:6px 0 0;font-size:15px;font-weight:700;color:{ACCENT};">
            クーポンで {it['price']}<span style="font-size:11px;">円</span>{off}
          </p>
          <p style="margin:8px 0 0;">
            <a href="{url}" style="font-size:11px;font-weight:700;color:{ACCENT};text-decoration:none;">商品ページ ＞</a>
          </p>
        </td></tr>
        </table>
      </td>'''


def card_grid(prods: list[dict]) -> str:
    cards = [product_card(p) for p in prods]
    rows = []
    for i in range(0, len(cards), 2):
        rows.append("    <tr>\n" + "\n".join(cards[i:i+2]) + "\n    </tr>")
    return "\n".join(rows)


def page(title: str, inner: str) -> str:
    return f'''<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<script async src="https://www.googletagmanager.com/gtm.js?id=GTM-MRDQVWRJ"></script>
<script>
  window.dataLayer = window.dataLayer || [];
  function gtag(){dataLayer.push(arguments);}
  gtag('js', new Date());
</script>
</head>
<body style="margin:0;padding:0;background:{PAGE_BG};">
<table width="100%" cellpadding="0" cellspacing="0" border="0" style="background:{PAGE_BG};">
<tr><td align="center" style="padding:24px 12px;">
<table width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:720px;font-family:{FONT};color:{DARK};">
{inner}
</table>
</td></tr>
</table>
</body>
</html>
'''


NOTES = f'''<tr><td style="padding:26px 0 0;">
  <p style="margin:0;font-size:11px;line-height:1.9;color:{FAINT};">
    ※表示価格はクーポン適用時の税込価格です。クーポンの適用条件・有効期限・在庫状況は各商品ページをご確認ください。<br>
    ※画像はイメージです。実際の色味と異なる場合があります。<br>
    ※価格・ラインナップは予告なく変更となる場合があります。
  </p>
</td></tr>'''


def main() -> int:
    ap = argparse.ArgumentParser(description="AKI商品紹介ブログ（カテゴリ別ページ）を生成する")
    ap.add_argument("--csv", type=Path, default=DEFAULT_CSV)
    ap.add_argument("--cat", type=Path, default=DEFAULT_CAT)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help="メインページの出力先")
    ap.add_argument("--per-category", type=int, default=10, help="1カテゴリの掲載数（既定10）")
    ap.add_argument("--pickup", type=int, default=6, help="メインページのPICK UP数")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--md", type=Path, default=None, help="下書きMarkdownの出力先")
    args = ap.parse_args()

    items_rows = read_csv_auto(args.csv)
    cat_rows = read_csv_auto(args.cat)

    items: dict[str, dict] = {}
    for r in items_rows[1:]:
        if len(r) < 4 or not r[2].strip():
            continue
        name = r[2]
        m = NAME_RE.match(name)
        price = PRICE_RE.search(name)
        off = OFF_RE.search(name)
        items[r[0]] = dict(
            code=r[0], name=name,
            body=m.group("body") if m else name,
            price=price.group("price") if price else "",
            off=off.group("off") if off else "",
            desc=" ".join(r[3:7]),
        )

    cats: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for r in cat_rows[1:]:
        if len(r) < 6 or r[1] not in items:
            continue
        try:
            pr = int(r[4])
        except ValueError:
            pr = 999999999
        cats[r[3]].append((r[1], pr))

    # ---- カテゴリごとに商品を選ぶ（カテゴリ間で重複しない）
    picked: dict[str, list[dict]] = {}
    totals: dict[str, int] = {}
    used: set[str] = set()

    def select(pool, exclude_used: bool) -> list[dict]:
        chosen = []
        for code, _pri in pool:
            if len(chosen) >= args.per_category:
                break
            if exclude_used and code in used:
                continue
            it = items[code]
            if "image" not in it:
                it["image"] = pick_image(code, it["desc"])
            if it["image"]:
                chosen.append(it)
        return chosen

    for cat_name, _code, _anchor, sources in CATEGORIES:
        pool_map: dict[str, int] = {}
        for src in sources:
            for cat_key, pr in cats.items():
                if cat_key == src or cat_key.startswith(src + "\\"):
                    for item_code, pri in pr:
                        pool_map[item_code] = min(pool_map.get(item_code, pri), pri)
        totals[cat_name] = len(pool_map)
        pool = sorted(
            pool_map.items(),
            key=lambda kv: (-sum(1 for kw in SEASON_KW if kw in items[kv[0]]["body"]), kv[1]),
        )
        chosen = select(pool, exclude_used=True)
        if len(chosen) < args.per_category:
            extra = [c for c in select(pool, exclude_used=False)
                     if c["code"] not in {x["code"] for x in chosen}]
            chosen += extra[: args.per_category - len(chosen)]
        used.update(c["code"] for c in chosen)
        picked[cat_name] = chosen
        print(f"{cat_name:<14} 候補{len(pool_map):4d} → 掲載{len(chosen)}", file=sys.stderr)

    # ---- メインページ
    base = args.out.with_suffix("")
    cat_file = {a: f"{base.name}-cat-{a}.html" for _n, _c, a, _s in CATEGORIES}

    nav_tiles = []
    for cat_name, _code, anchor, _src in CATEGORIES:
        nav_tiles.append(f'''      <td width="50%" style="padding:5px;">
        <table width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#fdfaf8;border:1px solid #f0e2dd;">
        <tr><td style="padding:12px 12px;">
          <a href="{cat_file[anchor]}" target="_blank" rel="noopener" style="display:block;text-decoration:none;">
            <span style="display:block;font-size:14px;font-weight:700;color:{DARK};line-height:1.4;">{esc(cat_name)}</span>
            <span style="display:block;margin-top:3px;font-size:11px;letter-spacing:.04em;color:{FAINT};">{totals[cat_name]} items ＞</span>
          </a>
        </td></tr>
        </table>
      </td>''')
    nav_rows = []
    for i in range(0, len(nav_tiles), 2):
        nav_rows.append("    <tr>\n" + "\n".join(nav_tiles[i:i+2]) + "\n    </tr>")

    pickup = [it for it in picked["2026新作アイテム"][: args.pickup]]

    main_inner = f'''<!-- カテゴリーナビ -->
<tr><td style="padding:0 0 22px;">
<table width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#ffffff;">
<tr><td style="padding:16px 18px 4px;">
  <p style="margin:0;font-size:11px;letter-spacing:.18em;color:{ACCENT};">CATEGORY</p>
  <p style="margin:4px 0 0;font-size:13px;color:{MUTED};">カテゴリーを選ぶと、商品一覧が新しいタブで開きます</p>
</td></tr>
<tr><td style="padding:6px 12px 12px;">
<table width="100%" cellpadding="0" cellspacing="0" border="0">
{chr(10).join(nav_rows)}
</table>
</td></tr>
</table>
</td></tr>

<!-- タイトル -->
<tr><td style="padding:0 0 6px;">
  <p style="margin:0;font-size:12px;letter-spacing:.18em;color:{ACCENT};">AKI / aki-select</p>
  <h1 style="margin:8px 0 0;font-size:26px;line-height:1.45;font-weight:700;color:{DARK};">
    40%OFFクーポンで<br>秋冬コーデをアップデート
  </h1>
  <p style="margin:12px 0 0;font-size:14px;line-height:1.9;color:{MUTED};">
    気になるカテゴリーを選ぶと、そのカテゴリーの商品10点が新しいタブで開きます。
    クーポンで、どのアイテムも40%OFF。気になっていたあの1枚を、この機会に。
  </p>
</td></tr>

<!-- クーポン告知 -->
<tr><td style="padding:18px 0 4px;">
  <table width="100%" cellpadding="0" cellspacing="0" border="0" style="background:{ACCENT};">
  <tr><td align="center" style="padding:18px 14px;">
    <p style="margin:0;font-size:12px;letter-spacing:.16em;color:#f7e9e5;">LIMITED COUPON</p>
    <p style="margin:6px 0 0;font-size:24px;font-weight:700;color:#ffffff;">クーポンで 40%OFF</p>
    <p style="margin:6px 0 0;font-size:13px;color:#f7e9e5;">各商品ページでクーポンを取得</p>
  </td></tr>
  </table>
</td></tr>

<!-- PICK UP -->
<tr><td style="padding:30px 0 0;">
  <p style="margin:0;font-size:11px;letter-spacing:.18em;color:{ACCENT};">PICK UP</p>
  <p style="margin:6px 0 10px;font-size:19px;font-weight:700;color:{DARK};">今週の新作ピックアップ</p>
  <table width="100%" cellpadding="0" cellspacing="0" border="0">
{card_grid(pickup)}
  </table>
</td></tr>

{NOTES}'''

    main_html = page("【AKI】40%OFFクーポン｜カテゴリーから秋冬コーデを探す", main_inner)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(main_html, encoding="utf-8")
    print(f"メイン: {args.out}", file=sys.stderr)

    # ---- カテゴリページ
    for cat_name, code, anchor, _src in CATEGORIES:
        prods = picked[cat_name]
        inner = f'''<tr><td style="padding:0 0 14px;">
  <p style="margin:0;font-size:11px;letter-spacing:.18em;color:{ACCENT};">AKI / aki-select</p>
  <p style="margin:6px 0 0;font-size:24px;font-weight:700;color:{DARK};">{esc(cat_name)}</p>
  <p style="margin:8px 0 0;font-size:12px;color:{MUTED};">
    クーポンで40%OFF ／ 全{totals[cat_name]}商品から{len(prods)}点を表示
  </p>
  <p style="margin:10px 0 0;font-size:12px;">
    <a href="{base.name}.html" style="color:{ACCENT};text-decoration:none;">＜ ブログに戻る</a>
    　
    <a href="https://item.rakuten.co.jp/{SHOP}/c/{code}/" target="_blank" rel="noopener" style="color:{ACCENT};text-decoration:none;">このカテゴリの商品をすべて見る ＞</a>
  </p>
</td></tr>

<tr><td style="padding:0 0 6px;">
  <table width="100%" cellpadding="0" cellspacing="0" border="0">
{card_grid(prods)}
  </table>
</td></tr>

<tr><td align="right" style="padding:0 8px 10px;">
  <a href="{base.name}.html" style="font-size:11px;color:{FAINT};text-decoration:none;">＜ ブログに戻る</a>
</td></tr>

{NOTES}'''
        out = args.out.with_name(cat_file[anchor])
        out.write_text(page(f"{cat_name}｜AKI 40%OFFクーポン", inner), encoding="utf-8")
        print(f"　{cat_name}: {out.name} ({len(prods)}点)", file=sys.stderr)

    # ---- 下書きMarkdown
    if args.md:
        lines = ["## カテゴリー（新しいタブで商品一覧が開きます）", "",
                 "| カテゴリー | 商品数 | ページ |", "|---|---|---|"]
        for cat_name, _c, anchor, _s in CATEGORIES:
            lines.append(f"| {cat_name} | {totals[cat_name]} | {cat_file[anchor]} |")
        lines += ["", "---", "", "## PICK UP", ""]
        for it in pickup:
            lines.append(f"- {short_title(it['body'], words=5, limit=50)}"
                         f"（クーポンで {it['price']}円）"
                         f" https://item.rakuten.co.jp/{SHOP}/{it['code']}/")
        lines += ["", "---", ""]
        for cat_name, code, anchor, _s in CATEGORIES:
            lines += [f"## {cat_name}（{len(picked[cat_name])}点）", "",
                      f"ページ：{cat_file[anchor]}",
                      f"全商品：https://item.rakuten.co.jp/{SHOP}/c/{code}/", ""]
            for it in picked[cat_name]:
                lines.append(f"- {short_title(it['body'], words=6, limit=60)}"
                             f"（クーポンで {it['price']}円）"
                             f" https://item.rakuten.co.jp/{SHOP}/{it['code']}/")
            lines.append("")
        lines += ["※表示価格はクーポン適用時の税込価格です。", ""]
        args.md.write_text("\n".join(lines), encoding="utf-8")
        print(f"下書き: {args.md}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
