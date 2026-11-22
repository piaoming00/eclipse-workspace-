#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ブログ用の sitemap.xml を生成する。

  - 指定ディレクトリ内の HTML を列挙（メインページを先頭、カテゴリページは表示順）
  - lastmod はファイルの更新日（--lastmod で固定可）
  - 公開URL（--base-url）とファイル名を結合して <loc> を作る

使い方:
  python3 script/build-blog-sitemap.py --base-url https://example.com/blog/2026/
  python3 script/build-blog-sitemap.py --base-url https://aki-select.jp/blog/ \
      --dir items/2026-11/blog --lastmod 2026-11-22
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DIR = ROOT / "blog" / "2026"
DEFAULT_BASE = "https://example.com/blog/2026/"

# カテゴリページの表示順（メインページのナビと同じ順）
CATEGORY_ORDER = ["new", "tops", "knit", "outer", "onepiece", "bottoms", "skirt", "office"]


def sort_key(path: Path, main_name: str) -> tuple[int, int, str]:
    if path.name == main_name:
        return (0, 0, path.name)
    for i, key in enumerate(CATEGORY_ORDER, start=1):
        if path.name.endswith(f"-cat-{key}.html"):
            return (1, i, path.name)
    return (2, 99, path.name)


def main() -> int:
    ap = argparse.ArgumentParser(description="ブログの sitemap.xml を生成する")
    ap.add_argument("--dir", type=Path, default=DEFAULT_DIR, help="HTMLがあるディレクトリ")
    ap.add_argument("--base-url", default=DEFAULT_BASE, help="公開URLのベース（末尾 / 付き）")
    ap.add_argument("--out", type=Path, default=None, help="出力先（既定 <dir>/sitemap.xml）")
    ap.add_argument("--main", default="aki-blog.html", help="メインページのファイル名")
    ap.add_argument("--lastmod", default=None,
                    help="lastmod を固定する（YYYY-MM-DD）。未指定ならファイルの更新日")
    ap.add_argument("--changefreq", default="weekly")
    ap.add_argument("--priority-main", default="1.0")
    ap.add_argument("--priority-cat", default="0.8")
    args = ap.parse_args()

    if not args.dir.is_dir():
        print(f"[ERROR] ディレクトリがありません: {args.dir}", file=sys.stderr)
        return 1
    base = args.base_url if args.base_url.endswith("/") else args.base_url + "/"

    pages = sorted(args.dir.glob("*.html"), key=lambda p: sort_key(p, args.main))
    if not pages:
        print(f"[ERROR] HTMLがありません: {args.dir}", file=sys.stderr)
        return 1
    if not any(p.name == args.main for p in pages):
        print(f"[WARN] メインページ {args.main} が見つかりません", file=sys.stderr)

    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for p in pages:
        if args.lastmod:
            lastmod = args.lastmod
        else:
            lastmod = dt.datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d")
        priority = args.priority_main if p.name == args.main else args.priority_cat
        loc = base + p.name
        lines += [
            "  <url>",
            f"    <loc>{escape(loc)}</loc>",
            f"    <lastmod>{lastmod}</lastmod>",
            f"    <changefreq>{args.changefreq}</changefreq>",
            f"    <priority>{priority}</priority>",
            "  </url>",
        ]
    lines.append("</urlset>")
    xml = "\n".join(lines) + "\n"

    out = args.out or (args.dir / "sitemap.xml")
    out.write_text(xml, encoding="utf-8")
    print(f"URL数: {len(pages)}", file=sys.stderr)
    print(f"書き出し: {out}", file=sys.stderr)
    print(f"ベースURL: {base}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
