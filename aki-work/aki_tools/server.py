#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AKI楽天管理ツール（ローカルWebアプリ）

  python3 aki_tools/server.py
  → ブラウザで http://127.0.0.1:8765 を開く

収録ツール
  - カテゴリ編集ツール（/）
      - category.xlsx（カテゴリ対応表）を画面から読み込んで表示・編集
      - item-cat_aki.csv / item-cat_cocomomo.csv を画面から読み込んで商品ごとに照合
      - COCOMOMO → AKI のカテゴリ変換結果をプレビュー（書き込みなし）
      - item-cat_aki.csv へ適用（自動バックアップ + レポート出力）/ 変換結果をダウンロード
      - 楽天 RMS API から AKI 店舗の商品カテゴリ一覧（item-cat.csv）を取得
  - COCOMOMO画像ダウンロードツール（/image）
      - COCOMOMO（sljapan1）の商品画像を一括ダウンロード
  - 商品編集ツール（/item-edit）
      - RMS API で商品を取得し、商品名のクーポン表記を差し替え

既存の script/expand-item-cat-aki-categories.py と
script/download-item-images-sljapan1.py / script/edit-item-name-coupon.py の
ロジックをそのまま利用する。
"""

from __future__ import annotations

import argparse
import base64
import binascii
import csv
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

import openpyxl
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter

sys.dont_write_bytecode = True

TOOL_DIR = Path(__file__).resolve().parent  # aki-work/aki_tools
ROOT = TOOL_DIR.parent                     # aki-work
CAT_DIR = ROOT / "category"                  # カテゴリデータは category に置く

MAPPING = CAT_DIR / "category.xlsx"
AKI = CAT_DIR / "item-cat_aki.csv"
COCO = CAT_DIR / "item-cat_cocomomo.csv"
REPORT = CAT_DIR / "report-item-cat-aki-expand.csv"
BAK = CAT_DIR / "bak"
INDEX = TOOL_DIR / "index.html"
IMAGE_HTML = TOOL_DIR / "image.html"
ITEM_EDIT_HTML = TOOL_DIR / "item-edit.html"
NORMAL_ITEM_HTML = TOOL_DIR / "normal-item.html"
SCRIPT = ROOT / "script" / "expand-item-cat-aki-categories.py"
NORMAL_ITEM_SCRIPT = ROOT / "script" / "build-normal-item-csv.py"
IMAGE_SCRIPT = ROOT / "script" / "download-item-images-sljapan1.py"
ITEM_EDIT_SCRIPT = ROOT / "script" / "edit-item-name-coupon.py"
CREDENTIALS = TOOL_DIR / "rakuten-api.json"
COCOMO_CREDENTIALS = TOOL_DIR / "cocomo-api.json"

# 店舗 → API認証情報ファイル（環境変数はそれぞれ RAKUTEN_* / COCOMO_* を優先）
SHOP_CREDENTIALS = {
    "aki-select": CREDENTIALS,
    "sljapan1": COCOMO_CREDENTIALS,
}

CATEGORY_API_URL = (
    "https://api.rms.rakuten.co.jp/es/2.0/categories/shop-category-trees/"
    "category-set-ids/0?categorysetfields=TITLE&categoryfields=TITLE"
)
ITEM_SEARCH_API_URL = "https://api.rms.rakuten.co.jp/es/2.0/items/search"
# 商品部分更新API（items.patch）: PATCH /es/2.0/items/manage-numbers/{manageNumber}
ITEMS_PATCH_URL = "https://api.rms.rakuten.co.jp/es/2.0/items/manage-numbers/%s"
ITEM_CAT_HEADER = [
    "コントロールカラム",
    "商品管理番号（商品URL）",
    "商品名",
    "表示先カテゴリ",
    "優先度",
    "URL",
    "1ページ複数形式",
]
ITEM_CAT_DEFAULT_PRIORITY = "1"
CATEGORY_CACHE_TTL = 300
_categories_cache = {}  # shop -> {"at": 0.0, "data": None}
_itemcat_cache = {}

TARGET_SHOP = "aki-select"
ID_RE = re.compile(r"^\d{10}$")
LOCK = threading.Lock()

# 画面から読み込んだファイル（None なら category/ のファイルを使う）
UPLOAD_MAX = 32 * 1024 * 1024
_uploads = {"mapping": None, "aki": None, "coco": None}


# ---------------------------------------------------------------- 変換ロジック
def load_script_module():
    if not SCRIPT.exists():
        raise RuntimeError("変換スクリプトが見つかりません: %s" % SCRIPT)
    spec = importlib.util.spec_from_file_location("expand_item_cat_aki", str(SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


S = load_script_module()


def load_image_module():
    if not IMAGE_SCRIPT.exists():
        raise RuntimeError("画像ダウンロードスクリプトが見つかりません: %s" % IMAGE_SCRIPT)
    spec = importlib.util.spec_from_file_location(
        "download_item_images_sljapan1", str(IMAGE_SCRIPT)
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


try:
    IM = load_image_module()
except RuntimeError as e:
    IM = None
    sys.stderr.write("[WARN] %s（COCOMOMO画像ダウンロードツールは利用できません）\n" % e)

IMAGE_JOB = {
    "running": False,
    "total": 0,
    "done": 0,
    "results": [],
    "started_at": None,
    "finished_at": None,
    "error": None,
    "out": "",
}
IMAGE_JOB_LOCK = threading.Lock()


def load_item_edit_module():
    if not ITEM_EDIT_SCRIPT.exists():
        raise RuntimeError("商品編集スクリプトが見つかりません: %s" % ITEM_EDIT_SCRIPT)
    spec = importlib.util.spec_from_file_location(
        "edit_item_name_coupon", str(ITEM_EDIT_SCRIPT)
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


try:
    IE = load_item_edit_module()
except RuntimeError as e:
    IE = None
    sys.stderr.write("[WARN] %s（商品編集ツールは利用できません）\n" % e)


def load_normal_item_module():
    if not NORMAL_ITEM_SCRIPT.exists():
        raise RuntimeError("商品登録スクリプトが見つかりません: %s" % NORMAL_ITEM_SCRIPT)
    spec = importlib.util.spec_from_file_location(
        "build_normal_item_csv", str(NORMAL_ITEM_SCRIPT)
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


try:
    NI = load_normal_item_module()
except Exception as e:  # noqa: BLE001
    NI = None
    sys.stderr.write("[WARN] %s（商品登録ツールは利用できません）\n" % e)

# 商品登録ツールの状態（画面から読み込んだCSV / ディレクトリ一覧）
_normal_item = {
    "csv_name": None,
    "header": None,
    "item_row": None,
    "dir_name": None,
    "dir_rows": [],
    "built": None,
    "built_at": None,
}
NORMAL_ITEM_LOCK = threading.Lock()

ITEM_EDIT_JOB = {
    "running": False,
    "done": False,
    "total": 0,
    "results": [],
    "stats": {},
    "date_text": "",
    "off_text": "",
    "xlsx": "",
    "error": None,
    "started_at": None,
    "finished_at": None,
}
ITEM_EDIT_JOB_LOCK = threading.Lock()

ITEM_PRICE_JOB = {
    "running": False,
    "done": False,
    "total": 0,
    "results": [],
    "stats": {},
    "xlsx": "",
    "error": None,
    "started_at": None,
    "finished_at": None,
}
ITEM_PRICE_JOB_LOCK = threading.Lock()

# 画面からアップロードされた単価表（None なら items の既定ファイル）
_item_edit_xlsx_upload = {"path": None, "name": ""}


# ---------------------------------------------------------------- ユーティリティ
class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def cell_id(value):
    """セルの値をカテゴリID文字列にそろえる（数値で入っていても0埋め）。"""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, int):
        return str(value).zfill(10)
    return str(value).strip()


def cell_text(value):
    if value is None:
        return ""
    return str(value).strip()


def rel(path):
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def file_info(path):
    if not path.exists():
        return {"exists": False, "mtime": None, "size": 0, "path": rel(path)}
    st = path.stat()
    return {
        "exists": True,
        "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
        "size": st.st_size,
        "path": rel(path),
    }


# ---------------------------------------------------------------- アップロードCSV
def decode_csv_bytes(raw):
    for enc in ("utf-8-sig", "cp932", "utf-8"):
        try:
            text = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        try:
            rows = list(csv.reader(io.StringIO(text)))
        except csv.Error as e:
            raise ApiError(400, "CSVを解析できません: %s" % e)
        if rows:
            return rows, enc
    raise ApiError(400, "文字コードを判定できません（cp932 / UTF-8 で保存してください）")


def detect_kind(rows):
    counts = {"aki-select": 0, "sljapan1": 0}
    for row in rows[1:301]:
        shop, _code = S.parse_url(row[5] if len(row) > 5 else "")
        if shop in counts:
            counts[shop] += 1
    if counts["sljapan1"] > counts["aki-select"]:
        return "coco"
    return "aki"


def normalize_upload(rows, filename, kind):
    rows = [r for r in rows if any((c or "").strip() for c in r)]
    if len(rows) < 2:
        raise ApiError(400, "データ行がありません: %s" % filename)

    header = rows[0]
    if len(header) < 7:
        raise ApiError(400, "列数が足りません（7列必要）: %s" % filename)
    if "商品管理番号" not in header[1] or "url" not in header[5].lower():
        raise ApiError(
            400,
            "RMSのカテゴリCSVではないようです（ヘッダーを確認してください）: %s" % filename,
        )

    out = [header[:7]]
    for idx, row in enumerate(rows[1:], start=2):
        if len(row) < 7:
            raise ApiError(400, "%d行目の列数が足りません（7列必要）" % idx)
        out.append(row[:7])

    if kind not in ("aki", "coco"):
        kind = detect_kind(out)
    return kind, out


def upload_payload(kind, name, rows, encoding, size):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _uploads[kind] = {
        "name": name,
        "rows": rows,
        "encoding": encoding,
        "loaded_at": now,
        "size": size,
    }
    invalidate()
    meta = state_payload()
    label = "AKI商品カテゴ一覧" if kind == "aki" else "COCOMOMO商品カテゴ一覧"
    return {
        "ok": True,
        "kind": kind,
        "name": name,
        "encoding": encoding,
        "rows": len(rows) - 1,
        "message": "%s を読み込みました（%s / %d行）" % (label, name, len(rows) - 1),
        "state": meta,
    }


def read_mapping_rows():
    wb = openpyxl.load_workbook(str(MAPPING), data_only=True, read_only=True)
    ws = wb["カテゴリ"] if "カテゴリ" in wb.sheetnames else wb.worksheets[0]
    rows = read_mapping_sheet(ws)
    wb.close()
    return rows


def read_mapping_sheet(ws):
    rows = []
    for r in ws.iter_rows(min_row=2, values_only=True):
        if r is None or len(r) < 4:
            continue
        name, coco, aki = cell_text(r[1]), cell_id(r[2]), cell_id(r[3])
        if not (name or coco or aki):
            continue
        rows.append({"no": len(rows) + 1, "name": name, "coco": coco, "aki": aki})
    return rows


def parse_mapping_xlsx(raw, filename):
    """読み込んだ category.xlsx から対応表を取り出す。"""
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
    except Exception:
        raise ApiError(400, "xlsx を読み込めませんでした: %s" % filename)
    try:
        ws = wb["カテゴリ"] if "カテゴリ" in wb.sheetnames else wb.worksheets[0]
        header = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), None) or ()
        if len(header) < 4 or "NO" not in str(header[0] or "").upper():
            raise ApiError(400, "カテゴリ対応表の形式ではありません（1行目: NO. / 表示先カテゴリ / カテゴリ(COCOMOMO) / カテゴリ(AKI)）")
        rows = read_mapping_sheet(ws)
    finally:
        wb.close()
    if not rows:
        raise ApiError(400, "対応表にデータ行がありません: %s" % filename)
    return rows


def build_mapping_index(rows):
    by_name, by_coco, by_aki = {}, {}, {}
    for row in rows:
        if not (row["name"] and row["coco"] and row["aki"]):
            continue
        entry = {"name": row["name"], "coco": row["coco"], "aki": row["aki"]}
        by_name[S.normalize_category(entry["name"])] = entry
        by_coco[entry["coco"]] = entry
        by_aki[entry["aki"]] = entry
    return by_name, by_coco, by_aki


def write_mapping_sheet(ws, rows):
    if ws.max_row >= 2:
        ws.delete_rows(2, ws.max_row)
    for i, row in enumerate(rows, start=2):
        ws.cell(i, 1, row["no"])
        for col, key in ((2, "name"), (3, "coco"), (4, "aki")):
            c = ws.cell(i, col, row[key])
            c.number_format = "@"
            c.alignment = Alignment(vertical="top", wrap_text=(key == "name"))
    widths = {1: 8, 2: 46, 3: 22, 4: 22}
    for col, width in widths.items():
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.freeze_panes = "A2"


def mapping_xlsx_bytes(rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "カテゴリ"
    ws.append(["NO.", "表示先カテゴリ", "カテゴリ(COCOMOMO)", "カテゴリ(AKI)"])
    write_mapping_sheet(ws, rows)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


# ---------------------------------------------------------------- 楽天カテゴリAPI
def load_rakuten_credentials(shop="aki-select"):
    """環境変数 → ローカル設定ファイルの順で認証情報を読む。"""
    path = SHOP_CREDENTIALS.get(shop, CREDENTIALS)
    env_prefix = "RAKUTEN" if shop == "aki-select" else "COCOMO"
    service_secret = os.environ.get(env_prefix + "_SERVICE_SECRET", "").strip()
    license_key = os.environ.get(env_prefix + "_LICENSE_KEY", "").strip()
    expires = ""
    if path.exists():
        try:
            cfg = json.loads(path.read_text(encoding="utf-8"))
            if not service_secret:
                service_secret = str(cfg.get("serviceSecret") or "").strip()
            if not license_key:
                license_key = str(cfg.get("licenseKey") or "").strip()
            expires = str(cfg.get("expires") or "").strip()
        except (OSError, ValueError):
            pass
    return service_secret, license_key, expires


def rakuten_status():
    service_secret, license_key, expires = load_rakuten_credentials("aki-select")
    cached = _itemcat_cache.get("aki-select", {}).get("data")
    return {
        "configured": bool(service_secret and license_key),
        "expires": expires or None,
        "cached": bool(cached),
        "cached_at": cached["fetched_at"] if cached else None,
        "count": cached["count"] if cached else 0,
        "items": cached["items"] if cached else 0,
        "categories": cached["categories"] if cached else 0,
        "source": "env" if os.environ.get("RAKUTEN_SERVICE_SECRET") else (
            "file" if CREDENTIALS.exists() else "none"
        ),
    }


def flatten_category_tree(root, shop="aki-select"):
    out = []

    def walk(nodes, parent_id, depth, parent_path):
        for node in nodes or []:
            category = (node or {}).get("category") or {}
            raw_id = str(category.get("categoryId") or "").strip()
            if not raw_id:
                continue
            title = str(category.get("title") or "").strip()
            padded = raw_id if len(raw_id) >= 10 else raw_id.zfill(10)
            path = (parent_path + "\\" + title) if parent_path else title
            out.append(
                {
                    "id": padded,
                    "rawId": raw_id,
                    "name": title,
                    "path": path,
                    "parent": parent_id,
                    "depth": depth,
                    "url": "https://item.rakuten.co.jp/%s/c/%s/" % (shop, padded),
                }
            )
            walk((node or {}).get("children") or [], padded, depth + 1, path)

    walk((root or {}).get("children") or [], "", 1, "")
    return out


def _api_error_text(raw, status):
    try:
        doc = json.loads(raw.decode("utf-8"))
        errors = doc.get("errors") or []
        if errors:
            first = errors[0] or {}
            return str(first.get("message") or first.get("code") or "")
    except (UnicodeDecodeError, ValueError):
        pass
    return "HTTP %s" % status


def fetch_categories(force=False, shop="aki-select"):
    entry = _categories_cache.get(shop) or {"at": 0.0, "data": None}
    now = time.time()
    cached = entry["data"]
    if not force and cached and now - entry["at"] < CATEGORY_CACHE_TTL:
        return cached

    service_secret, license_key, expires = load_rakuten_credentials(shop)
    if not service_secret or not license_key:
        raise ApiError(
            400,
            "楽天APIの認証情報が設定されていません。%s に serviceSecret / licenseKey を設定してください。"
            % rel(SHOP_CREDENTIALS.get(shop, CREDENTIALS)),
        )

    token = base64.b64encode(
        (service_secret + ":" + license_key).encode("utf-8")
    ).decode("ascii")
    headers = {
        "Authorization": "ESA " + token,
        "Accept": "application/json",
        "User-Agent": "aki-tool/1.0",
    }

    raw = None
    for attempt in range(2):
        request = urllib.request.Request(CATEGORY_API_URL, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
            break
        except urllib.error.HTTPError as e:
            body = e.read(4096)
            if e.code == 429 and attempt == 0:
                time.sleep(1.5)
                continue
            message = _api_error_text(body, e.code)
            if e.code == 401:
                message = "認証に失敗しました（serviceSecret / licenseKey を確認してください）"
            elif e.code == 403:
                message = "APIの利用権限がありません（ライセンスを確認してください）"
            elif e.code == 429:
                message = "APIの回数制限（QPS）に達しました。少し待って再実行してください。"
            raise ApiError(400 if e.code < 500 else 502, "楽天APIエラー: " + message)
        except Exception as e:
            raise ApiError(502, "楽天APIに接続できません: %s" % e)

    if raw is None:
        raise ApiError(502, "楽天APIから応答がありませんでした。")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ApiError(502, "楽天APIの応答を解析できませんでした。")

    categories = flatten_category_tree(doc.get("rootNode"), shop)
    if not categories:
        raise ApiError(502, "カテゴリが取得できませんでした。")

    data = {
        "categories": categories,
        "count": len(categories),
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "expires": expires or None,
        "category_set": str((doc.get("categorySet") or {}).get("title") or "").strip(),
    }
    _categories_cache[shop] = {"at": time.time(), "data": data}
    return data


def fetch_item_categories(force=False, shop="aki-select"):
    """RMS API から商品カテゴリ一覧（item-cat.csv 相当）を取得する。

    RMS API は商品ごとのカテゴリ割当（優先度込み）を直接返さないため、
    ショップカテゴリツリー × カテゴリID絞り込みの商品検索を組み合わせて
    item-cat.csv と同じ 7 列の行を再構成する。
    優先度は API で取得できないため固定値（ITEM_CAT_DEFAULT_PRIORITY）で埋める。
    shop: "aki-select" / "sljapan1"（COCOMOMO）
    """
    entry = _itemcat_cache.get(shop) or {"at": 0.0, "data": None}
    now = time.time()
    cached = entry["data"]
    if not force and cached and now - entry["at"] < CATEGORY_CACHE_TTL:
        return cached

    tree = fetch_categories(force=force, shop=shop)["categories"]

    service_secret, license_key, expires = load_rakuten_credentials(shop)
    if not service_secret or not license_key:
        raise ApiError(
            400,
            "楽天APIの認証情報が設定されていません。%s に serviceSecret / licenseKey を設定してください。"
            % rel(SHOP_CREDENTIALS.get(shop, CREDENTIALS)),
        )
    token = base64.b64encode(
        (service_secret + ":" + license_key).encode("utf-8")
    ).decode("ascii")
    headers = {
        "Authorization": "ESA " + token,
        "Accept": "application/json",
        "User-Agent": "aki-tool/1.0",
    }

    def get_json(url):
        for attempt in range(4):
            request = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    raw = response.read()
                return json.loads(raw.decode("utf-8"))
            except urllib.error.HTTPError as e:
                body = e.read(4096)
                if e.code == 429 and attempt < 3:
                    time.sleep(1.5 + attempt)
                    continue
                message = _api_error_text(body, e.code)
                if e.code == 401:
                    message = "認証に失敗しました（serviceSecret / licenseKey を確認してください）"
                elif e.code == 403:
                    message = "APIの利用権限がありません（ライセンスを確認してください）"
                elif e.code == 429:
                    message = "APIの回数制限（QPS）に達しました。少し待って再実行してください。"
                raise ApiError(400 if e.code < 500 else 502, "楽天APIエラー: " + message)
            except Exception as e:
                raise ApiError(502, "楽天APIに接続できません: %s" % e)
        raise ApiError(502, "楽天APIから応答がありませんでした。")

    rows = []
    seen = set()
    for category in tree:
        raw_id = category["rawId"]
        offset = 0
        num_found = None
        while True:
            doc = get_json(
                "%s?categoryId=%s&offset=%d" % (ITEM_SEARCH_API_URL, raw_id, offset)
            )
            if num_found is None:
                num_found = int(doc.get("numFound") or 0)
            results = doc.get("results") or []
            for result in results:
                item = (result or {}).get("item") or {}
                manage = str(item.get("manageNumber") or "").strip()
                title = str(item.get("title") or "").strip()
                if not manage:
                    continue
                key = (manage, category["id"])
                if key in seen:
                    continue
                seen.add(key)
                rows.append(
                    [
                        "",
                        manage,
                        title,
                        category["path"],
                        ITEM_CAT_DEFAULT_PRIORITY,
                        category["url"],
                        "",
                    ]
                )
            offset += len(results)
            if not results or offset >= num_found:
                break
            time.sleep(0.12)
        time.sleep(0.12)

    data = {
        "rows": rows,
        "count": len(rows),
        "items": len({r[1] for r in rows}),
        "categories": len({r[3] for r in rows}),
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "expires": expires or None,
        "priority_note": "優先度はAPIで取得できないため「%s」で出力しています"
        % ITEM_CAT_DEFAULT_PRIORITY,
    }
    _itemcat_cache[shop] = {"at": time.time(), "data": data}
    return data


# ---------------------------------------------------------------- データキャッシュ
_cache = {"key": None, "data": None}


def _latest_match(patterns):
    """CAT_DIR 内のパターンに一致する最新ファイルを返す（無ければ None）。"""
    if not CAT_DIR.is_dir():
        return None
    best = None
    for pat in patterns:
        for p in CAT_DIR.glob(pat):
            if not p.is_file() or p.name.startswith("."):
                continue
            if best is None or p.stat().st_mtime > best.stat().st_mtime:
                best = p
    return best


def resolve_data_file(preferred, patterns):
    """既定ファイル名が無ければ、日付付きの最新ファイルを探す。"""
    if preferred.exists():
        return preferred
    return _latest_match(patterns)


def _mtimes():
    key = []
    aki_p = resolve_data_file(AKI, ["item-cat-*.csv", "item-cat_aki*.csv"])
    coco_p = resolve_data_file(COCO, ["item-cat_cocomomo*.csv"])
    for p in (MAPPING, aki_p, coco_p):
        try:
            st = p.stat()
            key.append((p.name, st.st_mtime_ns, st.st_size))
        except (OSError, AttributeError):
            key.append((getattr(p, "name", ""), 0, 0))
    return tuple(key)


def get_data(force=False):
    with LOCK:
        key = _mtimes()
        if not force and _cache["data"] is not None and _cache["key"] == key:
            return _cache["data"]

        up_mapping = _uploads.get("mapping")
        up_aki = _uploads.get("aki")
        up_coco = _uploads.get("coco")

        if up_mapping:
            mapping_rows = up_mapping["rows"]
            mapping_source = {
                "type": "upload",
                "name": up_mapping["name"],
                "path": "",
                "encoding": "xlsx",
                "loaded_at": up_mapping["loaded_at"],
                "updated_at": up_mapping.get("updated_at"),
            }
        elif MAPPING.exists():
            mapping_rows = read_mapping_rows()
            mapping_source = {
                "type": "file",
                "name": MAPPING.name,
                "path": rel(MAPPING),
                "encoding": "xlsx",
                "loaded_at": None,
                "updated_at": None,
            }
        else:
            mapping_rows = []
            mapping_source = {"type": "missing", "name": "", "path": rel(MAPPING), "encoding": "", "loaded_at": None}
        by_name, by_coco, by_aki = build_mapping_index(mapping_rows)

        if up_aki:
            aki_all, aki_enc = up_aki["rows"], up_aki["encoding"]
            aki_source = {
                "type": "upload",
                "name": up_aki["name"],
                "path": "",
                "encoding": aki_enc,
                "loaded_at": up_aki["loaded_at"],
            }
        else:
            aki_file = resolve_data_file(AKI, ["item-cat-*.csv", "item-cat_aki*.csv"])
            if aki_file is not None:
                aki_all, aki_enc = S.read_csv_auto(aki_file)
                aki_source = {
                    "type": "file",
                    "name": aki_file.name,
                    "path": rel(aki_file),
                    "encoding": aki_enc,
                    "loaded_at": None,
                }
            else:
                aki_all, aki_enc = None, ""
                aki_source = {"type": "missing", "name": "", "path": rel(AKI), "encoding": "", "loaded_at": None}

        if up_coco:
            coco_all, coco_enc = up_coco["rows"], up_coco["encoding"]
            coco_source = {
                "type": "upload",
                "name": up_coco["name"],
                "path": "",
                "encoding": coco_enc,
                "loaded_at": up_coco["loaded_at"],
            }
        else:
            coco_file = resolve_data_file(COCO, ["item-cat_cocomomo*.csv"])
            if coco_file is not None:
                coco_all, coco_enc = S.read_csv_auto(coco_file)
                coco_source = {
                    "type": "file",
                    "name": coco_file.name,
                    "path": rel(coco_file),
                    "encoding": coco_enc,
                    "loaded_at": None,
                }
            else:
                coco_all, coco_enc = None, ""
                coco_source = {"type": "missing", "name": "", "path": rel(COCO), "encoding": "", "loaded_at": None}

        header = aki_all[0] if aki_all else [
            "コントロールカラム", "商品管理番号（商品URL）", "商品名", "表示先カテゴリ", "優先度", "URL", "1ページ複数形式",
        ]
        aki_rows = aki_all[1:] if aki_all else []
        coco_rows_body = coco_all[1:] if coco_all else []
        coco_by_item = S.load_cocomomo(coco_rows_body)

        names, order = {}, []
        aki_codes, aki_pairs = {}, {}
        rows_by_item = defaultdict(list)
        for row in aki_rows:
            item = row[1]
            if item not in names:
                names[item] = row[2]
                order.append(item)
            code = S.parse_url(row[5])[1]
            if code:
                aki_codes.setdefault(code, row[3])
            aki_pairs[(item, code)] = row[4]
            rows_by_item[item].append(
                {"name": row[3], "pri": row[4], "code": code or "", "url": row[5]}
            )

        data = {
            "mapping_rows": mapping_rows,
            "by_name": by_name,
            "by_coco": by_coco,
            "by_aki": by_aki,
            "header": header,
            "aki_rows": aki_rows,
            "aki_enc": aki_enc,
            "coco_enc": coco_enc,
            "coco_by_item": coco_by_item,
            "names": names,
            "item_ids": order,
            "aki_codes": aki_codes,
            "aki_pairs": aki_pairs,
            "rows_by_item": rows_by_item,
            "sources": {"mapping": mapping_source, "aki": aki_source, "coco": coco_source},
            "loaded": {
                "mapping": bool(mapping_rows),
                "aki": aki_all is not None,
                "coco": coco_all is not None,
            },
            "aki_cat_count": len({r[3] for r in aki_rows}),
            "coco_item_count": len({r[1] for r in coco_rows_body}),
            "coco_rows": len(coco_rows_body),
        }
        _cache["key"] = key
        _cache["data"] = data
        return data


def invalidate():
    with LOCK:
        _cache["key"] = None
        _cache["data"] = None


# ---------------------------------------------------------------- 商品ごとの照合
def item_detail(data, item_id):
    if item_id not in data["names"]:
        raise ApiError(404, "商品が見つかりません: %s" % item_id)

    aki_rows = data["rows_by_item"].get(item_id, [])
    coco_rows = data["coco_by_item"].get(item_id, [])
    aki_pri = {r["code"]: r["pri"] for r in aki_rows if r["code"]}

    resolved_codes = {}
    coco_out = []
    for row in coco_rows:
        code = S.parse_url(row[5])[1]
        entry, how = S.resolve(code, row[3], data["by_coco"], data["by_name"])
        if entry is None:
            status = "unmapped"
            target_name, target_code = "", ""
        else:
            target_code = entry["aki"]
            target_name = data["aki_codes"].get(target_code) or S.to_aki_text(entry["name"])
            resolved_codes[target_code] = row[4]
            if target_code in aki_pri:
                same = S.priority_of(aki_pri[target_code]) == S.priority_of(row[4])
                status = "same" if same else "priority"
            else:
                status = "add"
        coco_out.append(
            {
                "name": row[3],
                "pri": row[4],
                "code": code or "",
                "target_name": target_name,
                "target_code": target_code,
                "status": status,
                "how": how,
            }
        )

    aki_out = []
    for row in aki_rows:
        code = row["code"]
        if code not in resolved_codes:
            status = "removed"
        elif S.priority_of(aki_pri.get(code)) != S.priority_of(resolved_codes[code]):
            status = "priority"
        else:
            status = "same"
        aki_out.append(dict(row, status=status))

    summary = {"add": 0, "priority": 0, "removed": 0, "unmapped": 0, "same": 0}
    for r in coco_out:
        if r["status"] in summary:
            summary[r["status"]] += 1
    summary["removed"] = sum(1 for r in aki_out if r["status"] == "removed")

    return {
        "id": item_id,
        "name": data["names"][item_id],
        "aki": aki_out,
        "coco": coco_out,
        "summary": summary,
    }


def items_payload(data, query=""):
    q = (query or "").strip().lower()
    out = []
    for item_id in sorted(data["item_ids"]):
        detail = item_detail(data, item_id)
        if q:
            hay = " ".join(
                [item_id, detail["name"]]
                + [r["name"] for r in detail["aki"]]
                + [r["name"] for r in detail["coco"]]
                + [r["target_name"] for r in detail["coco"]]
            ).lower()
            if q not in hay:
                continue
        out.append(
            {
                "id": item_id,
                "name": data["names"][item_id],
                "aki": len(detail["aki"]),
                "coco": len(detail["coco"]),
                "summary": detail["summary"],
            }
        )
    return out


# ---------------------------------------------------------------- 展開プレビュー
def run_expand(data):
    missing = []
    if not data["loaded"]["mapping"]:
        missing.append("カテゴリ対応表（category.xlsx）")
    if not data["loaded"]["aki"]:
        missing.append("AKI商品カテゴ一覧（item-cat_aki.csv）")
    if not data["loaded"]["coco"]:
        missing.append("COCOMOMO商品カテゴ一覧（item-cat_cocomomo.csv）")
    if missing:
        raise ApiError(400, "未読み込み: " + " / ".join(missing) + " を画面から読み込んでください。")

    out_rows, report, meta = S.expand(
        data["header"],
        data["aki_rows"],
        data["coco_by_item"],
        data["by_coco"],
        data["by_name"],
        data["by_aki"],
    )
    stats = meta["stats"]

    bad = []
    for r in out_rows[1:]:
        shop, code = S.parse_url(r[5])
        if shop != TARGET_SHOP or code not in data["by_aki"]:
            bad.append({"item": r[1], "category": r[3], "url": r[5]})

    seen = defaultdict(int)
    for r in out_rows[1:]:
        seen[(r[1], S.parse_url(r[5])[1])] += 1
    dup_rows = sum(v - 1 for v in seen.values() if v > 1)

    report_rows = report[1:]
    kinds = defaultdict(int)
    for r in report_rows:
        kinds[r[5]] += 1

    sample_id = "sa10886" if "sa10886" in data["names"] else (
        data["item_ids"][0] if data["item_ids"] else ""
    )
    sample = [r for r in out_rows[1:] if r[1] == sample_id][:30]

    payload = {
        "stats": {
            "total": stats.get("total", 0),
            "items": stats.get("items", 0),
            "categories": stats.get("categories", 0),
            "added": stats.get("added", 0),
            "merged": stats.get("merged", 0),
            "removed": stats.get("removed", 0),
            "priority_changed": stats.get("priority_changed", 0),
            "unmapped": stats.get("unmapped", 0),
            "aki_rows": stats.get("aki_rows", 0),
            "aki_items": stats.get("aki_items", 0),
        },
        "kinds": dict(kinds),
        "unmapped": [
            {"name": k, "count": v} for k, v in meta["unmapped"].most_common()
        ],
        "validation": {
            "ok": not bad and dup_rows == 0,
            "bad": len(bad),
            "bad_samples": bad[:10],
            "duplicates": dup_rows,
        },
        "report": report_rows,
        "sample": {"item": sample_id, "rows": sample},
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    return payload, out_rows, report


# ---------------------------------------------------------------- 保存
def validate_mapping_rows(rows):
    if not isinstance(rows, list) or not rows:
        raise ApiError(400, "対応表が空です。")
    if len(rows) > 3000:
        raise ApiError(400, "行数が多すぎます（3000行まで）。")

    errors = []
    seen_coco, seen_name = {}, {}
    cleaned = []
    for i, row in enumerate(rows, start=1):
        name = cell_text(row.get("name"))
        coco = cell_text(row.get("coco"))
        aki = cell_text(row.get("aki"))
        if not name and not coco and not aki:
            continue
        if not name:
            errors.append("%d行目: 表示先カテゴリが空です" % i)
        if not ID_RE.match(coco):
            errors.append("%d行目: カテゴリ(COCOMOMO) は10桁の数字で入力してください（%r）" % (i, coco))
        if not ID_RE.match(aki):
            errors.append("%d行目: カテゴリ(AKI) は10桁の数字で入力してください（%r）" % (i, aki))
        if name:
            key = S.normalize_category(name)
            if key in seen_name:
                errors.append("%d行目: 表示先カテゴリが重複しています（%d行目と同じ）" % (i, seen_name[key]))
            else:
                seen_name[key] = i
        if coco:
            if coco in seen_coco:
                errors.append("%d行目: COCOMOMO IDが重複しています（%d行目と同じ）" % (i, seen_coco[coco]))
            else:
                seen_coco[coco] = i
        cleaned.append({"no": len(cleaned) + 1, "name": name, "coco": coco, "aki": aki})

    if errors:
        raise ApiError(400, "\n".join(errors[:20]))
    if not cleaned:
        raise ApiError(400, "有効な行がありません。")
    return cleaned


def save_mapping(rows):
    cleaned = validate_mapping_rows(rows)

    # 画面から読み込んだ category.xlsx を使っている場合は、メモリ上の対応表を更新
    if _uploads.get("mapping"):
        _uploads["mapping"]["rows"] = cleaned
        _uploads["mapping"]["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        invalidate()
        return cleaned, "upload"

    BAK.mkdir(parents=True, exist_ok=True)
    if MAPPING.exists():
        stamp = datetime.now().strftime("%Y%m%d%H%M%S")
        shutil.copy2(str(MAPPING), str(BAK / ("category.bak-%s.xlsx" % stamp)))

    if MAPPING.exists():
        wb = openpyxl.load_workbook(str(MAPPING))
        ws = wb["カテゴリ"] if "カテゴリ" in wb.sheetnames else wb.worksheets[0]
    else:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "カテゴリ"
        ws.append(["NO.", "表示先カテゴリ", "カテゴリ(COCOMOMO)", "カテゴリ(AKI)"])
    write_mapping_sheet(ws, cleaned)

    wb.save(str(MAPPING))
    wb.close()
    invalidate()
    return cleaned, "file"


def apply_expand(data, force=False):
    payload, out_rows, report = run_expand(data)
    if not payload["validation"]["ok"] and not force:
        raise ApiError(
            400,
            "検証NGのため適用を中止しました（URL不正 %d行 / 重複 %d行）。"
            "プレビューで内容を確認してください。"
            % (payload["validation"]["bad"], payload["validation"]["duplicates"]),
        )

    BAK.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    backup = BAK / ("item-cat_aki.bak-%s.csv" % stamp)
    if AKI.exists():
        shutil.copy2(str(AKI), str(backup))
    else:
        backup = None

    tmp_csv = CAT_DIR / ".item-cat_aki.tmp.csv"
    tmp_report = CAT_DIR / ".report.tmp.csv"
    try:
        S.write_csv_shiftjis(tmp_csv, out_rows)
        S.write_report(tmp_report, report)
        os.replace(str(tmp_csv), str(AKI))
        os.replace(str(tmp_report), str(REPORT))
    finally:
        for p in (tmp_csv, tmp_report):
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass

    if _uploads.get("aki"):
        # 読み込んだファイルを使っていた場合は、メモリ上の内容も展開後へ更新する
        _uploads["aki"]["rows"] = out_rows
        _uploads["aki"]["applied_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    invalidate()
    payload["applied"] = True
    payload["backup"] = rel(backup) if backup else ""
    payload["output"] = rel(AKI)
    payload["output_rows"] = len(out_rows) - 1
    payload["report_file"] = rel(REPORT)
    payload["source"] = data["sources"]["aki"]["name"]
    payload["download_url"] = "/api/export/aki.csv"
    return payload


# ---------------------------------------------------------------- HTTP
def state_payload():
    data = get_data()
    return {
        "mapping": {"rows": data["mapping_rows"], "count": len(data["mapping_rows"])},
        "data": {
            "aki": {
                "rows": len(data["aki_rows"]),
                "items": len(data["item_ids"]),
                "categories": data["aki_cat_count"],
                "encoding": data["aki_enc"],
            },
            "coco": {
                "rows": data["coco_rows"],
                "items": data["coco_item_count"],
                "encoding": data["coco_enc"],
            },
        },
        "files": {
            "mapping": file_info(MAPPING),
            "aki": file_info(AKI),
            "coco": file_info(COCO),
            "report": file_info(REPORT),
        },
        "sources": data["sources"],
        "loaded": data["loaded"],
        "rakuten": rakuten_status(),
        "paths": {
            "mapping": rel(MAPPING),
            "aki": rel(AKI),
            "coco": rel(COCO),
            "backup_dir": rel(BAK),
        },
    }


def report_csv_bytes(rows):
    import csv
    import io

    buf = io.StringIO()
    csv.writer(buf, lineterminator="\r\n").writerows(rows)
    return b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")


def csv_shiftjis_bytes(rows):
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL).writerow(rows[0])
    csv.writer(buf, lineterminator="\r\n", quoting=csv.QUOTE_ALL).writerows(rows[1:])
    return buf.getvalue().encode("cp932", errors="replace")


def export_payload(kind):
    """出力種別 → (bytes, ファイル名)。"""
    if kind == "categories":
        data = fetch_item_categories()
        date = data["fetched_at"][:10].replace("-", "")
        return csv_shiftjis_bytes([ITEM_CAT_HEADER] + data["rows"]), "item-cat-%s.csv" % date
    if kind == "cocomo-categories":
        data = fetch_item_categories(shop="sljapan1")
        date = data["fetched_at"][:10].replace("-", "")
        return csv_shiftjis_bytes([ITEM_CAT_HEADER] + data["rows"]), "item-cat_cocomomo-%s.csv" % date
    if kind == "item-edit":
        with ITEM_EDIT_JOB_LOCK:
            results = list(ITEM_EDIT_JOB["results"])
        if not results:
            raise ApiError(400, "まだ実行結果がありません。先に「実行」してください。")
        header = ["商品管理番号（商品URL）", "商品番号", "商品名"]
        rows = [header] + [[r["manage"], r["number"], r["new_name"]] for r in results]
        return csv_shiftjis_bytes(rows), "item-name-coupon-%s.csv" % datetime.now().strftime("%Y%m%d")
    if kind == "item-price":
        with ITEM_PRICE_JOB_LOCK:
            results = list(ITEM_PRICE_JOB["results"])
        if not results:
            raise ApiError(400, "まだ実行結果がありません。先に「実行」してください。")
        header = ["商品管理番号（商品URL）", "商品番号", "現在価格", "新価格"]
        rows = [header] + [
            [r["manage"], r["number"], r["current_price"] or "", r["new_price"] or ""]
            for r in results
        ]
        return csv_shiftjis_bytes(rows), "item-price-%s.csv" % datetime.now().strftime("%Y%m%d")

    data = get_data(force=True)
    if kind == "mapping":
        rows = data["mapping_rows"]
        if not rows:
            raise ApiError(400, "カテゴリ対応表が空です。")
        src = data["sources"]["mapping"]
        stem = Path(src["name"]).stem or "category"
        return mapping_xlsx_bytes(rows), "%s_edited.xlsx" % stem

    _payload, out_rows, report = run_expand(data)
    if kind == "aki":
        name = "item-cat_aki-expanded.csv"
        if _uploads.get("aki"):
            name = "%s_expanded.csv" % Path(_uploads["aki"]["name"]).stem
        return csv_shiftjis_bytes(out_rows), name
    if kind == "report":
        return report_csv_bytes(report), "report-item-cat-aki-expand.csv"
    raise ApiError(400, "不明な出力種別です: %s" % kind)


def save_export(kind, directory):
    raw = str(directory or "").strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        raw = raw[1:-1].strip()
    if not raw:
        raise ApiError(400, "保存先フォルダを指定してください。")

    target_dir = Path(raw).expanduser()
    if not target_dir.is_absolute():
        target_dir = (ROOT / target_dir).resolve()
    if target_dir.exists() and not target_dir.is_dir():
        raise ApiError(400, "保存先がフォルダではありません: %s" % target_dir)
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ApiError(400, "保存先フォルダを作成できません: %s" % e)

    body, name = export_payload(kind)
    target = target_dir / name
    tmp = target_dir / (".%s.tmp" % name)
    try:
        with open(str(tmp), "wb") as f:
            f.write(body)
        os.replace(str(tmp), str(target))
    except OSError as e:
        raise ApiError(500, "保存できません: %s" % e)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass

    return {
        "ok": True,
        "path": str(target),
        "dir": str(target_dir),
        "filename": name,
        "size": len(body),
        "message": "保存しました: %s" % target,
    }


def pick_save_folder():
    """macOS のフォルダ選択ダイアログを開く（サーバー側）。"""
    if sys.platform != "darwin":
        raise ApiError(501, "この環境ではフォルダ選択ダイアログを使えません。パスを直接入力してください。")
    script = 'POSIX path of (choose folder with prompt "保存先フォルダを選択")'
    try:
        proc = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=300,
        )
    except FileNotFoundError:
        raise ApiError(501, "osascript が見つかりません。パスを直接入力してください。")
    except subprocess.TimeoutExpired:
        return {"ok": False, "canceled": True}

    if proc.returncode != 0:
        err = (proc.stderr or "").strip()
        if "User canceled" in err or "(-128)" in err:
            return {"ok": False, "canceled": True}
        raise ApiError(500, "フォルダ選択に失敗しました: " + (err[:200] or "不明なエラー"))

    path = (proc.stdout or "").strip()
    if not path:
        return {"ok": False, "canceled": True}
    return {"ok": True, "path": path}


# ---------------------------------------------------------------- 画像ダウンロード
def start_image_download(codes, out, min_images, force_probe, workers):
    """COCOMOMO商品画像ダウンロードをバックグラウンドで実行する。"""
    global IMAGE_JOB
    with IMAGE_JOB_LOCK:
        IMAGE_JOB.update({
            "running": True,
            "total": len(codes),
            "done": 0,
            "results": [],
            "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "finished_at": None,
            "error": None,
            "out": out,
        })

    def run():
        try:
            with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
                futures = {
                    ex.submit(IM.process_code, c, out, min_images, force_probe): c
                    for c in codes
                }
                for fut in as_completed(futures):
                    result = fut.result() or {}
                    with IMAGE_JOB_LOCK:
                        if result:
                            IMAGE_JOB["results"].append(result)
                        IMAGE_JOB["done"] += 1
        except Exception as e:  # noqa: BLE001
            with IMAGE_JOB_LOCK:
                IMAGE_JOB["error"] = str(e)
        finally:
            with IMAGE_JOB_LOCK:
                IMAGE_JOB["running"] = False
                IMAGE_JOB["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    threading.Thread(target=run, daemon=True).start()


# ---------------------------------------------------------------- 商品編集（商品名クーポン表記 差し替え）
def _item_current_price(item):
    """商品の現在の販売価格（variants の standardPrice の最小値）を返す。"""
    variants = item.get("variants") or {}
    prices = []
    for v in variants.values():
        try:
            p = int(round(float(v.get("standardPrice") or 0)))
            if p > 0:
                prices.append(p)
        except (TypeError, ValueError):
            pass
    return min(prices) if prices else None


def _fetch_all_items():
    """RMS API から全商品（管理番号・商品番号・商品名・価格・SKU）を取得する。"""
    service_secret, license_key, expires = load_rakuten_credentials("aki-select")
    if not service_secret or not license_key:
        raise ApiError(
            400,
            "楽天APIの認証情報が設定されていません。%s に serviceSecret / licenseKey を設定してください。"
            % rel(CREDENTIALS),
        )
    token = base64.b64encode(
        (service_secret + ":" + license_key).encode("utf-8")
    ).decode("ascii")
    headers = {
        "Authorization": "ESA " + token,
        "Accept": "application/json",
        "User-Agent": "aki-tool/1.0",
    }

    def get_json(url):
        for attempt in range(4):
            request = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    raw = response.read()
                return json.loads(raw.decode("utf-8"))
            except urllib.error.HTTPError as e:
                body = e.read(4096)
                if e.code == 429 and attempt < 3:
                    time.sleep(1.5 + attempt)
                    continue
                message = _api_error_text(body, e.code)
                if e.code == 401:
                    message = "認証に失敗しました（serviceSecret / licenseKey を確認してください）"
                elif e.code == 403:
                    message = "APIの利用権限がありません（ライセンスを確認してください）"
                elif e.code == 429:
                    message = "APIの回数制限（QPS）に達しました。少し待って再実行してください。"
                raise ApiError(400 if e.code < 500 else 502, "楽天APIエラー: " + message)
            except Exception as e:
                raise ApiError(502, "楽天APIに接続できません: %s" % e)
        raise ApiError(502, "楽天APIから応答がありませんでした。")

    items = []
    offset = 0
    while True:
        doc = get_json("%s?offset=%d" % (ITEM_SEARCH_API_URL, offset))
        results = doc.get("results") or []
        for res in results:
            item = (res or {}).get("item") or {}
            manage = str(item.get("manageNumber") or "").strip()
            if not manage:
                continue
            items.append(
                {
                    "manage": manage,
                    "number": str(item.get("itemNumber") or "").strip(),
                    "title": str(item.get("title") or "").strip(),
                    "price": _item_current_price(item),
                    "variants": item.get("variants") or {},
                }
            )
        offset += len(results)
        num_found = int(doc.get("numFound") or 0)
        if not results or offset >= num_found:
            break
        time.sleep(0.1)
    return items


def _item_edit_xlsx_path():
    for p in (
        ROOT / "items" / "02.AKI単価設定.xlsx",
    ):
        if p.exists():
            return p
    return None


def _save_item_edit_xlsx(name, data_bytes):
    """アップロードされた単価表（xlsx）を一時保存して検証する。"""
    if len(data_bytes) > 32 * 1024 * 1024:
        raise ApiError(413, "ファイルが大きすぎます（32MBまで）。")
    if not data_bytes:
        raise ApiError(400, "ファイルが空です。")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data_bytes), read_only=True)
        wb.close()
    except Exception:
        raise ApiError(400, "xlsx を読み込めませんでした: %s" % name)
    path = TOOL_DIR / ".item-edit-upload.xlsx"
    try:
        path.write_bytes(data_bytes)
    except OSError as e:
        raise ApiError(500, "一時ファイルを保存できません: %s" % e)
    _item_edit_xlsx_upload["path"] = str(path)
    _item_edit_xlsx_upload["name"] = name
    return _item_edit_xlsx_upload


def start_item_edit(shape="full", keep_outlet=False, multi="min", date=None, xlsx_override=None):
    """RMS API で商品を取得し、商品名のクーポン表記を差し替える（バックグラウンド）。"""
    global ITEM_EDIT_JOB
    with ITEM_EDIT_JOB_LOCK:
        ITEM_EDIT_JOB.update({
            "running": True,
            "done": False,
            "total": 0,
            "results": [],
            "stats": {},
            "date_text": "",
            "off_text": "",
            "xlsx": "",
            "error": None,
            "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "finished_at": None,
        })

    def run():
        try:
            if IE is None:
                raise ApiError(400, "商品編集スクリプトが見つかりません。")
            if xlsx_override:
                xlsx = Path(xlsx_override)
                xlsx_label = _item_edit_xlsx_upload.get("name") or rel(xlsx)
            else:
                xlsx = _item_edit_xlsx_path()
                xlsx_label = rel(xlsx) if xlsx else ""
            if xlsx is None or not xlsx.exists():
                raise ApiError(400, "単価表（02.AKI単価設定.xlsx）が見つかりません。")

            if date:
                date_text = IE.fmt_date(date)
            else:
                date_text = IE.fmt_date(IE.read_cell(xlsx, "価格表", "F2"))
            off_text = IE.fmt_off(IE.read_cell(xlsx, "価格表", "F4"))
            table, _missing = IE.load_price_table(xlsx, "価格表", "M")

            items = _fetch_all_items()
            results = []
            stats = {}

            def bump(k):
                stats[k] = stats.get(k, 0) + 1

            for it in items:
                name = it["title"]
                key = IE.norm_key(it["manage"])
                recs = table.get(key, [])

                cur_price = None
                bm = IE.BRACKET_RE.match(name)
                if bm:
                    im = IE.INNER_RE.match(bm.group("inner"))
                    if im:
                        try:
                            cur_price = int(im.group("price").replace(",", ""))
                        except (ValueError, AttributeError):
                            cur_price = None

                if not recs:
                    new_name = IE.sanitize(name)
                    status = "単価表に無し"
                else:
                    chosen = IE.pick_price(recs, multi, cur_price)
                    price_text = IE.fmt_price(chosen["price"])
                    try:
                        new_name, info = IE.edit_name(
                            name, date_text, off_text, price_text, shape, keep_outlet
                        )
                        status = info["kind"]
                    except ValueError:
                        new_name = name
                        status = "エラー"

                new_name, _ob, cut = IE.truncate_cp932(IE.sanitize(new_name), 255)
                results.append({
                    "manage": it["manage"],
                    "number": it["number"],
                    "old_name": name,
                    "new_name": new_name,
                    "status": status,
                    "truncated": bool(cut),
                })
                bump(status)

            with ITEM_EDIT_JOB_LOCK:
                ITEM_EDIT_JOB["results"] = results
                ITEM_EDIT_JOB["stats"] = stats
                ITEM_EDIT_JOB["date_text"] = date_text
                ITEM_EDIT_JOB["off_text"] = off_text
                ITEM_EDIT_JOB["xlsx"] = xlsx_label
                ITEM_EDIT_JOB["total"] = len(items)
                ITEM_EDIT_JOB["done"] = True
        except Exception as e:  # noqa: BLE001
            with ITEM_EDIT_JOB_LOCK:
                ITEM_EDIT_JOB["error"] = str(e)
        finally:
            with ITEM_EDIT_JOB_LOCK:
                ITEM_EDIT_JOB["running"] = False
                ITEM_EDIT_JOB["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    threading.Thread(target=run, daemon=True).start()


def _rms_items_patch(manage_number, body):
    """RMS items.patch（商品部分更新）を実行する。

    PATCH /es/2.0/items/manage-numbers/{manageNumber}
    リクエストに含めた項目だけが更新される（部分更新）。
    成功時は 204 No Content（ボディなし）。
    """
    if not isinstance(body, dict) or not body:
        raise ApiError(400, "更新内容が空です。")

    service_secret, license_key, expires = load_rakuten_credentials("aki-select")
    if not service_secret or not license_key:
        raise ApiError(
            400,
            "楽天APIの認証情報が設定されていません。%s に serviceSecret / licenseKey を設定してください。"
            % rel(CREDENTIALS),
        )
    token = base64.b64encode(
        (service_secret + ":" + license_key).encode("utf-8")
    ).decode("ascii")
    headers = {
        "Authorization": "ESA " + token,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "aki-tool/1.0",
    }
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    # 仕様: manageNumber（パス）は大文字→小文字に自動変換
    url = ITEMS_PATCH_URL % str(manage_number).strip().lower()

    for attempt in range(3):
        request = urllib.request.Request(url, headers=headers, method="PATCH", data=payload)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
                status = getattr(response, "status", 200)
            if not raw.strip():
                return {"status": status, "body": None}
            try:
                return {"status": status, "body": json.loads(raw.decode("utf-8"))}
            except (UnicodeDecodeError, ValueError):
                return {"status": status, "body": None}
        except urllib.error.HTTPError as e:
            raw = e.read(4096)
            if e.code == 429 and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            message = _api_error_text(raw, e.code)
            if e.code == 401:
                message = "認証に失敗しました（serviceSecret / licenseKey を確認してください）"
            elif e.code == 403:
                message = "APIの利用権限がありません（ライセンスを確認してください）"
            elif e.code == 404:
                message = "商品が見つかりません（商品管理番号を確認してください）: %s" % manage_number
            elif e.code == 429:
                message = "APIの回数制限（QPS）に達しました。少し待って再実行してください。"
            raise ApiError(400 if e.code < 500 else 502, message)
        except Exception as e:  # noqa: BLE001
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise ApiError(502, "楽天APIに接続できません: %s" % e)
    raise ApiError(502, "楽天APIから応答がありませんでした。")


def _rms_item_update(manage_number, title):
    """items.patch で商品名（title）だけを部分更新する。"""
    if not title or not str(title).strip():
        raise ApiError(400, "商品名が空です。")
    return _rms_items_patch(manage_number, {"title": str(title)})


def apply_item_edit(manages=None):
    """差し替え結果を RMS API で aki-select に適用する。

    manages: 適用対象の商品管理番号リスト（None なら変更対象すべて）
    """
    with ITEM_EDIT_JOB_LOCK:
        results = list(ITEM_EDIT_JOB["results"])
    if not results:
        raise ApiError(400, "まだ実行結果がありません。先に「実行」してください。")

    changed = [r for r in results if r["status"] in ("更新", "追加")]
    if manages is not None:
        wanted = {str(m).strip().lower() for m in manages if str(m).strip()}
        changed = [r for r in changed if str(r["manage"]).lower() in wanted]
    if not changed:
        return {"ok": True, "applied": 0, "total": 0, "failed": 0, "failed_samples": [],
                "message": "変更がありません（選択された商品に変更はありません）。"}

    # 1件だけ試して、APIが商品更新に対応しているか確認する
    try:
        _rms_item_update(changed[0]["manage"], changed[0]["new_name"])
    except ApiError as e:
        raise ApiError(
            400,
            "RMS APIで商品名を更新できませんでした。このライセンスが商品検索のみ対応の場合は、"
            "CSVをダウンロードしてRMSの商品一括編集からアップロードしてください。（%s）" % e.message,
        )

    ok, failed = 0, []
    for r in changed:
        try:
            _rms_item_update(r["manage"], r["new_name"])
            ok += 1
        except ApiError as e:
            failed.append({"manage": r["manage"], "error": e.message})
        time.sleep(0.2)

    return {
        "ok": True,
        "applied": ok,
        "failed": len(failed),
        "failed_samples": failed[:5],
        "total": len(changed),
        "message": "適用しました: %d件（失敗 %d件）" % (ok, len(failed)),
    }


def _rms_item_category_update(manage_number, categories):
    """items.patch で商品のカテゴリ割当を更新する（1商品）。

    ※ RMS の items.patch / items.upsert にはカテゴリ割当の項目が存在しない。
      送ると IE0002（Unrecognized field "categories"）が返る。
      将来APIが対応した場合にそのまま動くよう、項目名は categories で送る。
    """
    body = {
        "categories": [
            {"categoryId": int(c["categoryId"]), "priority": int(c["priority"])}
            for c in categories
        ]
    }
    return _rms_items_patch(manage_number, body)


def _write_item_cat_csv(rows, filename):
    """item-cat CSV（cp932 / CRLF）を CAT_DIR に保存し、絶対パスを返す。"""
    CAT_DIR.mkdir(parents=True, exist_ok=True)
    target = CAT_DIR / filename
    body = csv_shiftjis_bytes([ITEM_CAT_HEADER] + rows)
    tmp = CAT_DIR / (".%s.tmp" % filename)
    try:
        with open(str(tmp), "wb") as f:
            f.write(body)
        os.replace(str(tmp), str(target))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    return target


def _rms_category_items_update(category_id, category_set_id, title, items):
    """CategoryAPI 2.0 の category.shop-categories.update で
    店舗カテゴリの商品割当を更新する。

    エンドポインド: PUT /es/2.0/categories/shop-categories/{categoryId}
    （PUT が 405 の場合は POST も試す）

    items: [{"itemUrl": 商品管理番号, "displaySequence": 優先度}] のリスト
    """
    service_secret, license_key, expires = load_rakuten_credentials("aki-select")
    if not service_secret or not license_key:
        raise ApiError(
            400,
            "楽天APIの認証情報が設定されていません。%s に serviceSecret / licenseKey を設定してください。"
            % rel(CREDENTIALS),
        )
    token = base64.b64encode(
        (service_secret + ":" + license_key).encode("utf-8")
    ).decode("ascii")
    headers = {
        "Authorization": "ESA " + token,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "aki-tool/1.0",
    }
    body = {
        "categorySetId": str(category_set_id),
        "title": title,
        "items": items,
    }
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    base = "https://api.rms.rakuten.co.jp/es/2.0/categories/shop-categories/%s" % category_id

    last_err = None
    for method, url in (("PUT", base), ("POST", base)):
        for attempt in range(2):
            request = urllib.request.Request(url, headers=headers, method=method, data=payload)
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    raw = response.read()
                    status = getattr(response, "status", 200)
                if not raw.strip():
                    return {"status": status, "body": None, "method": method}
                try:
                    return {"status": status, "body": json.loads(raw.decode("utf-8")), "method": method}
                except (UnicodeDecodeError, ValueError):
                    return {"status": status, "body": None, "method": method}
            except urllib.error.HTTPError as e:
                raw = e.read(4096)
                if e.code == 429 and attempt == 0:
                    time.sleep(1.5)
                    continue
                message = _api_error_text(raw, e.code)
                if e.code == 405:
                    message = "%s は許可されていません（405 Method Not Allowed）" % method
                elif e.code == 401:
                    message = "認証に失敗しました"
                elif e.code == 403:
                    message = "APIの利用権限がありません"
                last_err = ApiError(400 if e.code < 500 else 502, message)
                break
            except Exception as e:  # noqa: BLE001
                last_err = ApiError(502, "楽天APIに接続できません: %s" % e)
                break
    raise last_err or ApiError(502, "CategoryAPI から応答がありませんでした。")


def _category_api_verify(category_ids):
    """CategoryAPI 2.0 のショップカテゴリツリーで、対象カテゴリIDの存在を確認する。

    GET /es/2.0/categories/shop-category-trees/category-set-ids/0
    戻り値: (ok_ids, missing_ids, tree_count)
    """
    try:
        tree = fetch_categories(force=True, shop="aki-select")
    except ApiError as e:
        raise ApiError(400, "CategoryAPI 2.0 でカテゴリツリーを取得できませんでした: %s" % e.message)

    known = {c["id"] for c in tree["categories"]}
    ok, missing = [], []
    for cid in category_ids:
        (ok if cid in known else missing).append(cid)
    return ok, missing, tree["count"], {c["id"]: c for c in tree["categories"]}


def apply_item_cat_api(manages=None, force=False):
    """展開結果（item-cat のカテゴリ割当）を選択した商品だけ適用する。

    1) CategoryAPI 2.0 で AKI 店舗のカテゴリツリーを取得し、対象カテゴリIDの存在を確認
    2) items.patch で商品ごとにカテゴリ割当を更新（APIが対応していれば）
    3) APIがカテゴリ非対応（IE0002）の場合は、選択分のカテゴリCSVを
       category/ に保存して、そのパスを返す
    """
    data = get_data(force=True)
    payload, out_rows, _report = run_expand(data)
    if not payload["validation"]["ok"] and not force:
        raise ApiError(400, "検証NGのため適用を中止しました。プレビューで確認してください。")

    wanted = None
    if manages is not None:
        wanted = {str(m).strip().lower() for m in manages if str(m).strip()}
        if not wanted:
            raise ApiError(400, "適用する商品を選択してください。")

    by_item = defaultdict(list)
    rows_by_item = defaultdict(list)
    for row in out_rows[1:]:
        if len(row) < 6:
            continue
        manage = row[1]
        if wanted is not None and str(manage).lower() not in wanted:
            continue
        shop, code = S.parse_url(row[5])
        if shop == "aki-select" and code:
            by_item[manage].append({"categoryId": code, "priority": row[4]})
            rows_by_item[manage].append(row)

    if not by_item:
        raise ApiError(400, "適用するカテゴリ割当がありません。")

    # --- 1) CategoryAPI 2.0 で対象カテゴリIDの存在を確認 ---
    category_ids = sorted({c["categoryId"] for cats in by_item.values() for c in cats})
    ok_ids, missing_ids, tree_count, tree_by_id = _category_api_verify(category_ids)

    # --- 2) category.shop-categories.update でカテゴリ単位に商品割当を更新 ---
    by_category = defaultdict(list)
    for manage, cats in by_item.items():
        seen_ids = set()
        for c in cats:
            if c["categoryId"] in seen_ids:
                continue
            seen_ids.add(c["categoryId"])
            by_category[c["categoryId"]].append(
                {"itemUrl": manage, "displaySequence": int(c["priority"])}
            )

    api_err = None
    first_cat = next(iter(by_category))
    try:
        first_info = tree_by_id.get(first_cat) or {}
        _rms_category_items_update(
            first_cat, "0", first_info.get("name") or "", by_category[first_cat]
        )
    except ApiError as e:
        api_err = e.message

    if api_err is None:
        ok, failed = 0, []
        for cat_id, items in by_category.items():
            if cat_id == first_cat:
                ok += 1
                continue
            try:
                info = tree_by_id.get(cat_id) or {}
                _rms_category_items_update(cat_id, "0", info.get("name") or "", items)
                ok += 1
            except ApiError as e:
                failed.append({"categoryId": cat_id, "error": e.message})
            time.sleep(0.2)
        return {
            "ok": True,
            "api_supported": True,
            "applied": ok,
            "failed": len(failed),
            "failed_samples": failed[:5],
            "total": len(by_category),
            "items": len(by_item),
            "category_ok": len(ok_ids),
            "category_missing": missing_ids,
            "tree_count": tree_count,
            "message": "category.shop-categories.update で適用しました: %dカテゴリ（失敗 %dカテゴリ）"
            % (ok, len(failed)),
        }

    # --- 3) CategoryAPI の update が使えない → 選択分CSVを保存 ---
    selected_rows = []
    for manage in by_item:
        selected_rows.extend(rows_by_item[manage])
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = _write_item_cat_csv(selected_rows, "item-cat_selected-%s.csv" % stamp)

    verify_note = "CategoryAPI 2.0 存在確認: %d/%d カテゴリ OK" % (len(ok_ids), len(category_ids))
    if missing_ids:
        verify_note += "・未作成 %d件（%s）" % (
            len(missing_ids), ", ".join(missing_ids[:5])
        )

    return {
        "ok": True,
        "api_supported": False,
        "applied": 0,
        "failed": 0,
        "total": len(by_item),
        "rows": len(selected_rows),
        "file": str(path),
        "category_ok": len(ok_ids),
        "category_missing": missing_ids,
        "tree_count": tree_count,
        "verify": verify_note,
        "message": (
            "%s。category.shop-categories.update での更新に失敗したため（%s）、"
            "選択した %d商品・%d行のカテゴリCSVを保存しました。"
            "RMS の「カテゴリ一括登録」からアップロードしてください。"
            % (verify_note, api_err, len(by_item), len(selected_rows))
        ),
    }


# ---------------------------------------------------------------- 商品価格編集
def start_item_price_edit(multi="min"):
    """商品価格（K列）と現在価格の差分を確認する（バックグラウンド）。"""
    global ITEM_PRICE_JOB
    with ITEM_PRICE_JOB_LOCK:
        ITEM_PRICE_JOB.update({
            "running": True,
            "done": False,
            "total": 0,
            "results": [],
            "stats": {},
            "xlsx": "",
            "error": None,
            "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "finished_at": None,
        })

    def run():
        try:
            if IE is None:
                raise ApiError(400, "商品編集スクリプトが見つかりません。")
            xlsx = _item_edit_xlsx_path()
            if xlsx is None:
                raise ApiError(400, "単価表（02.AKI単価設定.xlsx）が見つかりません。")

            table, _missing = IE.load_price_table(xlsx, "価格表", "K")
            items = _fetch_all_items()
            results = []
            stats = {}

            def bump(k):
                stats[k] = stats.get(k, 0) + 1

            for it in items:
                key = IE.norm_key(it["manage"])
                recs = table.get(key, [])
                cur = it.get("price")
                if not recs:
                    new_price = cur
                    status = "単価表に無し"
                else:
                    chosen = IE.pick_price(recs, multi, cur)
                    new_price = int(round(chosen["price"]))
                    if cur is not None and new_price == cur:
                        status = "変更なし"
                    else:
                        status = "更新"
                results.append({
                    "manage": it["manage"],
                    "number": it["number"],
                    "current_price": cur,
                    "new_price": new_price,
                    "variants": list((it.get("variants") or {}).keys()),
                    "status": status,
                })
                bump(status)

            with ITEM_PRICE_JOB_LOCK:
                ITEM_PRICE_JOB["results"] = results
                ITEM_PRICE_JOB["stats"] = stats
                ITEM_PRICE_JOB["xlsx"] = rel(xlsx)
                ITEM_PRICE_JOB["total"] = len(items)
                ITEM_PRICE_JOB["done"] = True
        except Exception as e:  # noqa: BLE001
            with ITEM_PRICE_JOB_LOCK:
                ITEM_PRICE_JOB["error"] = str(e)
        finally:
            with ITEM_PRICE_JOB_LOCK:
                ITEM_PRICE_JOB["running"] = False
                ITEM_PRICE_JOB["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    threading.Thread(target=run, daemon=True).start()


def _rms_item_price_update(manage_number, price, variant_ids):
    """items.patch で商品価格（variants.*.standardPrice）を部分更新する。

    standardPrice は SKU 単位の項目のため、対象 SKU すべてに同じ価格を設定する。
    値は **文字列**で送る（仕様）。
    """
    if not variant_ids:
        raise ApiError(400, "SKU（バリエーション）が取得できないため価格を更新できません。")
    price_text = str(int(round(float(price))))
    body = {
        "variants": {
            str(sku): {"standardPrice": price_text} for sku in variant_ids
        }
    }
    return _rms_items_patch(manage_number, body)


def apply_item_price_api(manages=None):
    """商品価格の差し替え結果を RMS API で aki-select に適用する。

    manages: 適用対象の商品管理番号リスト（None なら変更対象すべて）
    """
    with ITEM_PRICE_JOB_LOCK:
        results = list(ITEM_PRICE_JOB["results"])
    if not results:
        raise ApiError(400, "まだ実行結果がありません。先に「実行」してください。")

    changed = [r for r in results if r["status"] == "更新"]
    if manages is not None:
        wanted = {str(m).strip().lower() for m in manages if str(m).strip()}
        changed = [r for r in changed if str(r["manage"]).lower() in wanted]
    if not changed:
        return {
            "ok": True, "applied": 0, "total": 0, "failed": 0, "failed_samples": [],
            "message": "変更がありません（選択された商品に価格変更はありません）。",
        }

    # 1件だけ試して、APIが商品更新に対応しているか確認する
    try:
        _rms_item_price_update(
            changed[0]["manage"], changed[0]["new_price"], changed[0].get("variants") or []
        )
    except ApiError as e:
        raise ApiError(
            400,
            "RMS APIで商品価格を更新できませんでした。（%s）" % e.message,
        )

    ok, failed = 0, []
    for r in changed:
        try:
            _rms_item_price_update(r["manage"], r["new_price"], r.get("variants") or [])
            ok += 1
        except ApiError as e:
            failed.append({"manage": r["manage"], "error": e.message})
        time.sleep(0.2)

    return {
        "ok": True,
        "applied": ok,
        "failed": len(failed),
        "failed_samples": failed[:5],
        "total": len(changed),
        "message": "適用しました: %d商品（失敗 %d商品）" % (ok, len(failed)),
    }


# ---------------------------------------------------------------- 商品登録ツール
NI_IMAGE_URL_DEFAULT = "https://image.rakuten.co.jp/sljapan1/cabinet"
NI_COLOR_ORDER_FILE = TOOL_DIR / "color-order.json"


def ni_load_color_orders():
    """商品管理番号ごとのカラー掲載順（バリエーション1選択肢定義の順）を読み込む"""
    try:
        data = json.loads(NI_COLOR_ORDER_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def ni_save_color_order(body):
    item_no = str(body.get("itemNo") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", item_no):
        raise ApiError(400, "商品管理番号が不正です。")
    cleaned = [str(x).strip() for x in (body.get("order") or []) if str(x).strip()]
    with NORMAL_ITEM_LOCK:
        orders = ni_load_color_orders()
        if cleaned:
            orders[item_no] = cleaned
        else:
            orders.pop(item_no, None)
        try:
            NI_COLOR_ORDER_FILE.write_text(
                json.dumps(orders, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
        except OSError as e:
            raise ApiError(500, "並び順を保存できませんでした: %s" % e)
    return {"ok": True, "itemNo": item_no, "order": cleaned}


def ni_require():
    if NI is None:
        raise ApiError(500, "商品登録スクリプトを読み込めませんでした（script/build-normal-item-csv.py）")


def ni_get(name):
    st = _normal_item
    h = st["header"] or []
    if name in h:
        return st["item_row"][h.index(name)]
    return ""


def ni_state_payload():
    st = _normal_item
    payload = {
        "csvName": st["csv_name"],
        "dirName": st["dir_name"],
        "dirRows": len(st["dir_rows"]),
        "imageUrl": NI_IMAGE_URL_DEFAULT,
        "arrival": NI.default_arrival() if NI else "",
        "colorOrder": [],
    }
    if not st["header"] or NI is None:
        return payload

    colors = [c for c in (ni_get("バリエーション1選択肢定義") or "").split("|") if c.strip()]
    sizes = [c for c in (ni_get("バリエーション2選択肢定義") or "").split("|") if c.strip()]
    price = ni_get("販売価格")
    if not price:
        hi = st["header"].index("販売価格") if "販売価格" in st["header"] else -1
        for r in st["rows"][1:]:
            if hi >= 0 and hi < len(r) and r[hi].strip():
                price = r[hi].strip()
                break

    base = "/07985602/%s" % (ni_get("商品管理番号（商品URL）") or "")
    if st["header"] and "商品画像パス1" in st["header"]:
        p1 = ni_get("商品画像パス1")
        if p1:
            base = p1.rsplit("/", 1)[0]

    payload.update(
        {
            "itemNo": ni_get("商品管理番号（商品URL）"),
            "itemTitle": ni_get("商品名"),
            "catch": ni_get("キャッチコピー"),
            "genreId": ni_get("ジャンルID"),
            "price": price,
            "basePath": base,
            "colors": [dict(NI.color_info(c), name=c) for c in colors],
            "colorOrder": ni_load_color_orders().get(ni_get("商品管理番号（商品URL）") or "", []),
            "sizes": sizes or ["FREE"],
            "imageCount": 0,
        }
    )
    # ジャンル候補
    keyword = payload["catch"] or ""
    if keyword and st["dir_rows"]:
        g = NI.match_genre(keyword, st["dir_rows"])
        payload["genreMatch"] = {
            "how": g["how"],
            "match": g["match"],
            "candidates": g["candidates"][:30],
        }
    return payload


def ni_load_csv(body):
    ni_require()
    name = os.path.basename(str(body.get("name") or "normal-item_新品登録用.csv"))
    try:
        raw = base64.b64decode(body.get("data") or "", validate=False)
    except (binascii.Error, ValueError):
        raise ApiError(400, "ファイルを読み取れませんでした。")
    if not raw:
        raise ApiError(400, "ファイルが空です。")
    if len(raw) > UPLOAD_MAX:
        raise ApiError(413, "ファイルが大きすぎます（32MBまで）。")
    try:
        rows, enc = NI.read_csv_bytes(raw)
    except ValueError as e:
        raise ApiError(400, str(e))
    if len(rows) < 2:
        raise ApiError(400, "商品行がありません。")
    with NORMAL_ITEM_LOCK:
        _normal_item.update(
            {
                "csv_name": name,
                "header": rows[0],
                "rows": rows,
                "item_row": rows[1],
                "built": None,
            }
        )
    return {"ok": True, "encoding": enc, "rows": len(rows) - 1, "state": ni_state_payload()}


def ni_load_dir(body):
    ni_require()
    name = os.path.basename(str(body.get("name") or "商品ディレクトリ一覧.xlsx"))
    try:
        raw = base64.b64decode(body.get("data") or "", validate=False)
    except (binascii.Error, ValueError):
        raise ApiError(400, "ファイルを読み取れませんでした。")
    if not raw:
        raise ApiError(400, "ファイルが空です。")
    try:
        index = NI.load_directory_index(raw, name)
    except Exception as e:  # noqa: BLE001
        raise ApiError(400, "ディレクトリ一覧を読み取れませんでした: %s" % e)
    if not index:
        raise ApiError(400, "ディレクトリ一覧に有効な行がありません。")
    with NORMAL_ITEM_LOCK:
        _normal_item.update({"dir_name": name, "dir_rows": index})
    return {"ok": True, "rows": len(index), "state": ni_state_payload()}


def ni_spec(body):
    """画面の設定 → build() 用 spec"""
    st = _normal_item
    if not st["header"]:
        raise ApiError(400, "先に normal-item CSV を読み込んでください。")
    colors = []
    for c in body.get("colors") or []:
        colors.append(
            {
                "name": str(c.get("name") or ""),
                "images": [int(x) for x in (c.get("images") or [])],
                "skuImage": str(c.get("skuImage") or ""),
                "code": str(c.get("code") or ""),
            }
        )
    count = int(body.get("count") or 0)
    images = {
        "main": body.get("main") or None,
        "all": body.get("all") or None,
        "colorvar": body.get("colorvar") or None,
        "detail": [x for x in (body.get("detail") or []) if x],
        "size": body.get("size") or None,
        "white": body.get("white") or None,
        "all_numbers": list(range(1, count + 1)),
    }
    return {
        "header": st["header"],
        "item_row": st["item_row"],
        "source_rows": st["rows"][1:] if st.get("rows") else [],
        "item_no": str(body.get("itemNo") or ni_get("商品管理番号（商品URL）")),
        "base_path": str(body.get("basePath") or ""),
        "image_url": str(body.get("imageUrl") or NI_IMAGE_URL_DEFAULT),
        "images": images,
        "colors": colors,
        "sizes": [str(s) for s in (body.get("sizes") or ["FREE"])],
        "price": str(body.get("price") or ""),
        "genre_id": str(body.get("genreId") or ""),
        "material": str(body.get("material") or ""),
        "jan": str(body.get("jan") or ""),
        "reserve": str(body.get("reserve") or "1"),
        "arrival": str(body.get("arrival") or ""),
    }


def ni_build(body):
    ni_require()
    built = NI.build(ni_spec(body))
    preview = []
    idx = {h: i for i, h in enumerate(built["normal"]["header"])}
    for r in built["normal"]["rows"]:
        sku = r[idx["SKU管理番号"]] if "SKU管理番号" in idx else ""
        if not str(sku).strip():
            continue
        preview.append(
            {
                "sku": sku,
                "color": r[idx["バリエーション項目選択肢1"]] if "バリエーション項目選択肢1" in idx else "",
                "size": r[idx["バリエーション項目選択肢2"]] if "バリエーション項目選択肢2" in idx else "",
                "price": r[idx["販売価格"]] if "販売価格" in idx else "",
                "skuImage": r[idx["SKU画像パス"]] if "SKU画像パス" in idx else "",
            }
        )
        if len(preview) >= 12:
            break
    with NORMAL_ITEM_LOCK:
        _normal_item["built"] = built
        _normal_item["built_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return {
        "ok": True,
        "summary": built["summary"],
        "warnings": built["warnings"],
        "preview": preview,
        "builtAt": _normal_item["built_at"],
    }


def ni_local_images(item_no):
    """ローカルにダウンロード済みの画像から枚数を推定"""
    numbers = []
    folder = None
    if item_no:
        cand = ROOT / "img" / "aki01" / "akipop" / "sljapan1" / item_no
        if cand.is_dir():
            folder = cand
            for p in cand.iterdir():
                if p.suffix.lower() in (".jpg", ".jpeg", ".png"):
                    try:
                        numbers.append(int(p.stem))
                    except ValueError:
                        continue
    numbers.sort()
    return {
        "itemNo": item_no,
        "local": bool(folder),
        "folder": str(folder) if folder else "",
        "count": (max(numbers) if numbers else 0),
        "numbers": numbers,
    }


NI_EXPORT_KINDS = {    "normal": ("normal", "normal-item"),
    "shoplist": ("shoplist", "normal-item-shopList"),
}


def ni_export(kind):
    ni_require()
    if kind not in NI_EXPORT_KINDS:
        raise ApiError(400, "出力種別が不正です。")
    with NORMAL_ITEM_LOCK:
        built = _normal_item.get("built")
    if not built:
        raise ApiError(400, "先にプレビューを実行してください。")
    key, prefix = NI_EXPORT_KINDS[kind]
    body = NI.write_csv_bytes([built[key]["header"]] + built[key]["rows"])
    item_no = built["summary"].get("item_no") or "item"
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    name = "%s_%s_%s.csv" % (prefix, item_no, stamp)
    return body, name


class Handler(BaseHTTPRequestHandler):
    server_version = "AkiAdmin/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("  %s %s\n" % (self.date_time_string(), fmt % args))

    # ---- helpers
    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path, ctype):
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 48 * 1024 * 1024:
            raise ApiError(413, "リクエストが大きすぎます。")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "JSONの形式が正しくありません。")

    def handle_api(self, method):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if method == "GET":
            if path == "/api/state":
                return self.send_json(state_payload())
            if path == "/api/image/status":
                with IMAGE_JOB_LOCK:
                    job = dict(IMAGE_JOB)
                    job["results"] = list(IMAGE_JOB["results"])
                return self.send_json(job)
            if path == "/api/item-edit/status":
                with ITEM_EDIT_JOB_LOCK:
                    job = dict(ITEM_EDIT_JOB)
                    job["results"] = list(ITEM_EDIT_JOB["results"])
                return self.send_json(job)
            if path == "/api/item-price/status":
                with ITEM_PRICE_JOB_LOCK:
                    job = dict(ITEM_PRICE_JOB)
                    job["results"] = list(ITEM_PRICE_JOB["results"])
                return self.send_json(job)
            if path == "/api/item-edit/export.csv":
                body, name = export_payload("item-edit")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=Shift_JIS")
                self.send_header("Cache-Control", "no-store")
                self.send_header(
                    "Content-Disposition",
                    'attachment; filename="item-name-coupon.csv"; filename*=UTF-8\'\'%s'
                    % quote(name),
                )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return None
            if path == "/api/item-price/export.csv":
                body, name = export_payload("item-price")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=Shift_JIS")
                self.send_header("Cache-Control", "no-store")
                self.send_header(
                    "Content-Disposition",
                    'attachment; filename="item-price.csv"; filename*=UTF-8\'\'%s'
                    % quote(name),
                )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return None
            if path == "/api/normal-item/state":
                return self.send_json(ni_state_payload())
            if path == "/api/normal-item/images":
                item_no = (query.get("itemNo") or [""])[0].strip()
                return self.send_json(ni_local_images(item_no))
            if path == "/api/normal-item/local-image":
                item_no = (query.get("itemNo") or [""])[0].strip()
                try:
                    number = int((query.get("n") or ["0"])[0])
                except ValueError:
                    number = 0
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", item_no or "") or number <= 0:
                    raise ApiError(400, "パラメータが不正です。")
                folder = ROOT / "img" / "aki01" / "akipop" / "sljapan1" / item_no
                for ext, ctype in ((".jpg", "image/jpeg"), (".jpeg", "image/jpeg"), (".png", "image/png")):
                    target = folder / ("%d%s" % (number, ext))
                    if target.is_file():
                        return self.send_file(target, ctype)
                return self.send_json({"error": "ローカル画像がありません"}, 404)
            if path == "/api/normal-item/export.csv":
                kind = (query.get("kind") or ["normal"])[0]
                payload, name = ni_export(kind)
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=Shift_JIS")
                self.send_header("Cache-Control", "no-store")
                self.send_header(
                    "Content-Disposition",
                    'attachment; filename="item.csv"; filename*=UTF-8\'\'%s' % quote(name),
                )
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return None
            if path == "/api/mapping":
                return self.send_json({"rows": get_data()["mapping_rows"]})
            if path == "/api/items":
                data = get_data()
                items = items_payload(data, (query.get("q") or [""])[0])
                return self.send_json({"items": items, "total": len(items)})
            if path.startswith("/api/items/"):
                item_id = unquote(path[len("/api/items/"):])
                return self.send_json(item_detail(get_data(), item_id))
            if path == "/api/report.csv":
                body, name = export_payload("report")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header(
                    "Content-Disposition",
                    "attachment; filename*=UTF-8''%s"
                    % quote(name),
                )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return None
            if path == "/api/export/aki.csv":
                body, name = export_payload("aki")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=Shift_JIS")
                self.send_header("Cache-Control", "no-store")
                self.send_header(
                    "Content-Disposition",
                    'attachment; filename="item-cat_aki-expanded.csv"; filename*=UTF-8\'\'%s'
                    % quote(name),
                )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return None
            if path == "/api/export/mapping.xlsx":
                body, name = export_payload("mapping")
                self.send_response(200)
                self.send_header(
                    "Content-Type",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
                self.send_header("Cache-Control", "no-store")
                self.send_header(
                    "Content-Disposition",
                    'attachment; filename="category_edited.xlsx"; filename*=UTF-8\'\'%s'
                    % quote(name),
                )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return None
            if path == "/api/rakuten/categories.csv":
                body, name = export_payload("categories")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=Shift_JIS")
                self.send_header("Cache-Control", "no-store")
                self.send_header(
                    "Content-Disposition",
                    'attachment; filename="item-cat.csv"; filename*=UTF-8\'\'%s'
                    % quote(name),
                )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return None
            if path == "/api/rakuten/cocomo-categories.csv":
                body, name = export_payload("cocomo-categories")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=Shift_JIS")
                self.send_header("Cache-Control", "no-store")
                self.send_header(
                    "Content-Disposition",
                    'attachment; filename="item-cat_cocomomo.csv"; filename*=UTF-8\'\'%s'
                    % quote(name),
                )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return None

        if method == "PUT" and path == "/api/mapping":
            body = self.read_json()
            rows, saved_to = save_mapping(body.get("rows") or [])
            message = (
                "対応表を更新しました（%d行）。xlsxダウンロードで保存できます。" % len(rows)
                if saved_to == "upload"
                else "対応表を保存しました（%d行）" % len(rows)
            )
            return self.send_json(
                {
                    "ok": True,
                    "saved_to": saved_to,
                    "mapping": {"rows": rows, "count": len(rows)},
                    "message": message,
                }
            )

        if method == "POST" and path == "/api/preview":
            payload, _out, _report = run_expand(get_data(force=True))
            return self.send_json(payload)

        if method == "POST" and path == "/api/upload":
            body = self.read_json()
            name = os.path.basename(str(body.get("name") or "upload.csv"))
            encoded = body.get("data") or ""
            try:
                raw = base64.b64decode(encoded, validate=False)
            except (binascii.Error, ValueError):
                raise ApiError(400, "ファイルを読み取れませんでした。")
            if not raw:
                raise ApiError(400, "ファイルが空です。")
            if len(raw) > UPLOAD_MAX:
                raise ApiError(413, "ファイルが大きすぎます（32MBまで）。")
            kind = str(body.get("kind") or "").strip().lower()
            if kind not in ("", "aki", "coco", "mapping"):
                raise ApiError(400, "読み込み種別が不正です。")

            if kind == "mapping" or name.lower().endswith(".xlsx"):
                rows = validate_mapping_rows(parse_mapping_xlsx(raw, name))
                now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                _uploads["mapping"] = {
                    "name": name,
                    "rows": rows,
                    "encoding": "xlsx",
                    "loaded_at": now,
                    "size": len(raw),
                }
                invalidate()
                return self.send_json(
                    {
                        "ok": True,
                        "kind": "mapping",
                        "name": name,
                        "encoding": "xlsx",
                        "rows": len(rows),
                        "message": "カテゴリ対応表 を読み込みました（%s / %d行）" % (name, len(rows)),
                        "state": state_payload(),
                    }
                )

            rows, encoding = decode_csv_bytes(raw)
            kind, rows = normalize_upload(rows, name, kind or None)
            return self.send_json(upload_payload(kind, name, rows, encoding, len(raw)))

        if method == "POST" and path == "/api/clear-upload":
            body = self.read_json()
            kind = str(body.get("kind") or "").strip().lower()
            if kind not in ("mapping", "aki", "coco"):
                raise ApiError(400, "読み込み種別が不正です。")
            _uploads[kind] = None
            invalidate()
            label = {"mapping": "カテゴリ対応表", "aki": "AKI商品カテゴ一覧", "coco": "COCOMOMO商品カテゴ一覧"}[kind]
            return self.send_json(
                {"ok": True, "message": label + "をツールのファイルに戻しました。", "state": state_payload()}
            )

        if method == "POST" and path == "/api/rakuten/categories":
            body = self.read_json()
            return self.send_json(fetch_item_categories(force=bool(body.get("force"))))

        if method == "POST" and path == "/api/rakuten/cocomo-categories":
            body = self.read_json()
            return self.send_json(
                fetch_item_categories(force=bool(body.get("force")), shop="sljapan1")
            )

        if method == "POST" and path == "/api/normal-item/load":
            body = self.read_json()
            kind = str(body.get("kind") or "csv")
            if kind == "dir":
                return self.send_json(ni_load_dir(body))
            return self.send_json(ni_load_csv(body))

        if method == "POST" and path == "/api/normal-item/preview":
            return self.send_json(ni_build(self.read_json()))

        if method == "POST" and path == "/api/normal-item/color-order":
            return self.send_json(ni_save_color_order(self.read_json()))

        if method == "POST" and path == "/api/normal-item/reset":
            with NORMAL_ITEM_LOCK:
                _normal_item.update(
                    {"csv_name": None, "header": None, "item_row": None,
                     "dir_name": None, "dir_rows": [], "built": None}
                )
            return self.send_json({"ok": True, "state": ni_state_payload()})

        if method == "POST" and path == "/api/item-edit/run":
            body = self.read_json()
            if IE is None:
                raise ApiError(400, "商品編集スクリプトが見つかりません。")
            with ITEM_EDIT_JOB_LOCK:
                if ITEM_EDIT_JOB["running"]:
                    raise ApiError(409, "商品編集を実行中です。完了してから再度実行してください。")
            shape = str(body.get("shape") or "full")
            if shape not in ("full", "preserve"):
                shape = "full"
            keep_outlet = bool(body.get("keep_outlet"))
            multi = str(body.get("multi") or "min")
            if multi not in ("min", "max", "first", "closest"):
                multi = "min"
            date = str(body.get("date") or "").strip() or None

            xlsx_name = str(body.get("xlsx_name") or "").strip()
            xlsx_data = str(body.get("xlsx_data") or "").strip()
            xlsx_override = None
            if xlsx_data:
                try:
                    raw = base64.b64decode(xlsx_data, validate=False)
                except (binascii.Error, ValueError):
                    raise ApiError(400, "単価表ファイルを読み取れませんでした。")
                saved = _save_item_edit_xlsx(xlsx_name or "02.AKI単価設定.xlsx", raw)
                xlsx_override = saved["path"]
            else:
                _item_edit_xlsx_upload["path"] = None
                _item_edit_xlsx_upload["name"] = ""

            start_item_edit(shape=shape, keep_outlet=keep_outlet, multi=multi, date=date, xlsx_override=xlsx_override)
            return self.send_json({"ok": True, "started": True})

        if method == "POST" and path == "/api/item-edit/apply":
            body = self.read_json()
            manages = body.get("manages")
            if manages is not None and not isinstance(manages, list):
                raise ApiError(400, "manages は配列で指定してください。")
            return self.send_json(apply_item_edit(manages=manages))

        if method == "POST" and path == "/api/item-price/run":
            body = self.read_json()
            if IE is None:
                raise ApiError(400, "商品編集スクリプトが見つかりません。")
            with ITEM_PRICE_JOB_LOCK:
                if ITEM_PRICE_JOB["running"]:
                    raise ApiError(409, "商品価格編集を実行中です。完了してから再度実行してください。")
            multi = str(body.get("multi") or "min")
            if multi not in ("min", "max", "first", "closest"):
                multi = "min"
            start_item_price_edit(multi=multi)
            return self.send_json({"ok": True, "started": True})

        if method == "POST" and path == "/api/item-price/apply":
            body = self.read_json()
            manages = body.get("manages")
            if manages is not None and not isinstance(manages, list):
                raise ApiError(400, "manages は配列で指定してください。")
            return self.send_json(apply_item_price_api(manages=manages))

        if method == "POST" and path == "/api/image/download":
            body = self.read_json()
            if IM is None:
                raise ApiError(400, "画像ダウンロードスクリプトが見つかりません。")
            codes = [str(c).strip().lower() for c in (body.get("codes") or [])]
            codes = [c for c in dict.fromkeys(codes) if c]
            if not codes:
                raise ApiError(400, "商品コードを入力してください。")
            if len(codes) > 5000:
                raise ApiError(400, "商品コードが多すぎます（5000件まで）。")
            with IMAGE_JOB_LOCK:
                if IMAGE_JOB["running"]:
                    raise ApiError(409, "画像ダウンロードを実行中です。完了してから再度実行してください。")

            raw_out = str(body.get("out") or "").strip()
            if raw_out:
                out_path = Path(raw_out).expanduser()
                if not out_path.is_absolute():
                    out_path = (ROOT / out_path).resolve()
            else:
                out_path = ROOT / "img" / "aki01" / "akipop"
            try:
                out_path.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                raise ApiError(400, "保存先フォルダを作成できません: %s" % e)

            try:
                min_images = int(body.get("min_images") or 0)
                workers = int(body.get("workers") or 5)
            except (TypeError, ValueError):
                raise ApiError(400, "数値の形式が正しくありません（min_images / workers）")
            workers = max(1, min(workers, 10))
            force_probe = bool(body.get("force_probe"))

            start_image_download(codes, str(out_path), min_images, force_probe, workers)
            return self.send_json(
                {"ok": True, "started": True, "total": len(codes), "out": str(out_path)}
            )

        if method == "POST" and path == "/api/save-export":
            body = self.read_json()
            kind = str(body.get("kind") or "").strip().lower()
            if kind not in ("aki", "mapping", "report", "categories", "cocomo-categories", "item-edit"):
                raise ApiError(400, "出力種別が不正です。")
            return self.send_json(save_export(kind, body.get("dir")))

        if method == "POST" and path == "/api/pick-folder":
            return self.send_json(pick_save_folder())

        if method == "POST" and path == "/api/apply":
            body = self.read_json()
            payload = apply_expand(get_data(force=True), force=bool(body.get("force")))
            return self.send_json(payload)

        if method == "POST" and path == "/api/apply-api":
            body = self.read_json()
            manages = body.get("manages")
            if manages is not None and not isinstance(manages, list):
                raise ApiError(400, "manages は配列で指定してください。")
            return self.send_json(
                apply_item_cat_api(manages=manages, force=bool(body.get("force")))
            )

        if method == "POST" and path == "/api/reload":
            invalidate()
            return self.send_json(state_payload())

        raise ApiError(404, "APIが見つかりません: %s" % path)

    # ---- verbs
    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            try:
                return self.send_file(INDEX, "text/html; charset=utf-8")
            except OSError:
                return self.send_json({"error": "index.html が見つかりません"}, 500)
        if path in ("/image", "/image.html"):
            try:
                return self.send_file(IMAGE_HTML, "text/html; charset=utf-8")
            except OSError:
                return self.send_json({"error": "image.html が見つかりません"}, 500)
        if path in ("/item-edit", "/item-edit.html"):
            try:
                return self.send_file(ITEM_EDIT_HTML, "text/html; charset=utf-8")
            except OSError:
                return self.send_json({"error": "item-edit.html が見つかりません"}, 500)
        if path in ("/normal-item", "/normal-item.html"):
            try:
                return self.send_file(NORMAL_ITEM_HTML, "text/html; charset=utf-8")
            except OSError:
                return self.send_json({"error": "normal-item.html が見つかりません"}, 500)
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return None
        try:
            return self.handle_api("GET")
        except ApiError as e:
            return self.send_json({"error": e.message}, e.status)
        except Exception as e:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            return self.send_json({"error": "サーバーエラー: %s" % e}, 500)

    def do_PUT(self):
        try:
            return self.handle_api("PUT")
        except ApiError as e:
            return self.send_json({"error": e.message}, e.status)
        except Exception as e:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            return self.send_json({"error": "サーバーエラー: %s" % e}, 500)

    def do_POST(self):
        try:
            return self.handle_api("POST")
        except ApiError as e:
            return self.send_json({"error": e.message}, e.status)
        except Exception as e:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            return self.send_json({"error": "サーバーエラー: %s" % e}, 500)


def free_port(host, start):
    for port in range(start, start + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((host, port))
                return port
            except OSError:
                continue
    raise SystemExit("空きポートが見つかりませんでした。")


def main():
    ap = argparse.ArgumentParser(description="AKI楽天管理ツール（ローカルWebアプリ）")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-open", action="store_true", help="ブラウザを自動で開かない")
    ap.add_argument("--data-dir", default="", help="対象フォルダを変更（テスト用）")
    args = ap.parse_args()

    if args.data_dir:
        global CAT_DIR, MAPPING, AKI, COCO, REPORT, BAK
        CAT_DIR = Path(args.data_dir).expanduser().resolve()
        MAPPING = CAT_DIR / "category.xlsx"
        AKI = CAT_DIR / "item-cat_aki.csv"
        COCO = CAT_DIR / "item-cat_cocomomo.csv"
        REPORT = CAT_DIR / "report-item-cat-aki-expand.csv"
        BAK = CAT_DIR / "bak"

    for p in (MAPPING, AKI, COCO):
        if not p.exists():
            print("[INFO] 未読み込み: %s（画面から読み込めます）" % rel(p))

    port = free_port(args.host, args.port)
    url = "http://%s:%d/" % (args.host, port)

    try:
        get_data(force=True)
    except ApiError as e:
        print("[WARN] %s" % e.message)

    httpd = ThreadingHTTPServer((args.host, port), Handler)
    print("")
    print("  AKI楽天管理ツール")
    print("  カテゴリ編集: %s" % url)
    print("  COCOMOMO画像ダウンロード: %simage" % url)
    print("  対象: %s" % rel(CAT_DIR))
    print("  停止: Ctrl+C")
    print("")
    if not args.no_open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n停止しました。")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
