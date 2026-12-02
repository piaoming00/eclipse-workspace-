#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
COCOMOMO楽天管理ツール（ローカルWebアプリ）

COCOMOMO（楽天店舗 sljapan1）の商品登録データ
（normal-item / normal-item-shopList）を新品登録用CSVから生成する。

処理ロジックは ../script/build-normal-item-csv.py をそのまま読み込んで使う。
（CLI と画面で結果が変わらない）

起動:
  python3 cocomom_tools/server.py
"""
from __future__ import annotations

import argparse
import base64
import binascii
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

sys.dont_write_bytecode = True

TOOL_DIR = Path(__file__).resolve().parent      # aki-work/cocomom_tools
ROOT = TOOL_DIR.parent                         # aki-work
NORMAL_ITEM_HTML = TOOL_DIR / "normal-item.html"
DOWNLOAD_HTML = TOOL_DIR / "download.html"
NORMAL_ITEM_SCRIPT = ROOT / "script" / "build-normal-item-csv.py"
DOWNLOAD_TEMPLATE = ROOT / "items" / "normal-item_新品登録用.csv"
NI_IMAGE_URL_DEFAULT = "https://image.rakuten.co.jp/sljapan1/cabinet"
NI_LOCAL_IMAGE_DIR = ("img", "aki01", "akipop", "sljapan1")
NI_COLOR_ORDER_FILE = TOOL_DIR / "color-order.json"
UPLOAD_MAX = 32 * 1024 * 1024
SHOP_LABEL = "COCOMOMO（sljapan1）"


# ---------------------------------------------------------------- スクリプト読み込み
def load_ni():
    if not NORMAL_ITEM_SCRIPT.exists():
        raise RuntimeError("商品登録スクリプトが見つかりません: %s" % NORMAL_ITEM_SCRIPT)
    spec = importlib.util.spec_from_file_location(
        "build_normal_item_csv", str(NORMAL_ITEM_SCRIPT)
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


try:
    NI = load_ni()
except RuntimeError as e:
    NI = None
    sys.stderr.write("[WARN] %s（商品登録ツールは利用できません）\n" % e)

# 商品ダウンロード（RMS API）
try:
    import cocomomo_download as DL
except Exception as e:  # noqa: BLE001
    DL = None
    sys.stderr.write("[WARN] cocomomo_download.py を読み込めません: %s\n" % e)

# 生成データ → RMS API（items.upsert）リクエスト
try:
    import items_apply as IA
except Exception as e:  # noqa: BLE001
    IA = None
    sys.stderr.write("[WARN] items_apply.py を読み込めません: %s\n" % e)

# 商品登録ツールの状態（画面から読み込んだCSV / ディレクトリ一覧）
_normal_item = {
    "csv_name": None,
    "header": None,
    "rows": [],
    "item_row": None,
    "dir_name": None,
    "dir_rows": [],
    "built": None,
    "built_products": [],
    "built_at": None,
}
NORMAL_ITEM_LOCK = threading.Lock()

APPLY_JOB = {
    "running": False,
    "done": 0,
    "total": 0,
    "ok": 0,
    "failed": 0,
    "results": [],
    "error": None,
    "started_at": None,
    "finished_at": None,
}
APPLY_LOCK = threading.Lock()

# 商品ダウンロードジョブ（RMS API → normal-item_新品登録用.csv）
DOWNLOAD_JOB = {
    "running": False,
    "done": 0,
    "total": 0,
    "ok": 0,
    "failed": 0,
    "rows": 0,
    "results": [],
    "warnings": [],
    "skipped": 0,
    "error": None,
    "started_at": None,
    "finished_at": None,
    "csv": None,
    "filename": None,
}
DOWNLOAD_LOCK = threading.Lock()


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def rel(path):
    try:
        return str(Path(path).relative_to(ROOT))
    except ValueError:
        return str(path)


# ---------------------------------------------------------------- カラー掲載順
def ni_load_color_orders():
    """商品管理番号ごとのカラー掲載順（バリエーション1選択肢定義の順）"""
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


# ---------------------------------------------------------------- 商品登録
def ni_require():
    if NI is None:
        raise ApiError(500, "商品登録スクリプトを読み込めませんでした（script/build-normal-item-csv.py）")


def ni_get(name):
    st = _normal_item
    h = st["header"] or []
    if name in h and st["item_row"]:
        return st["item_row"][h.index(name)]
    return ""


def ni_state_payload():
    st = _normal_item
    payload = {
        "shop": SHOP_LABEL,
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

    item_no = ni_get("商品管理番号（商品URL）")
    base = "/07985602/%s" % (item_no or "")
    if "商品画像パス1" in st["header"]:
        p1 = ni_get("商品画像パス1")
        if p1:
            base = p1.rsplit("/", 1)[0]

    payload.update(
        {
            "itemNo": item_no,
            "itemTitle": ni_get("商品名"),
            "catch": ni_get("キャッチコピー"),
            "genreId": ni_get("ジャンルID"),
            "price": price,
            "basePath": base,
            "colors": [dict(NI.color_info(c), name=c) for c in colors],
            "colorOrder": ni_load_color_orders().get(item_no or "", []),
            "sizes": sizes or ["FREE"],
            "imageCount": 0,
        }
    )
    products = ni_products()
    payload["products"] = [ni_product_meta(p) for p in products]
    payload["productCount"] = len(products)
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
                "built_products": [],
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


def ni_products():
    """読み込んだCSVを商品ごとに分割する（商品行・オプション行・SKU行）"""
    st = _normal_item
    header = st["header"] or []
    rows = st.get("rows") or []
    if not header or len(rows) < 2:
        return []
    idx = {h: i for i, h in enumerate(header)}

    def get(row, name):
        i = idx.get(name)
        if i is None or i >= len(row):
            return ""
        return str(row[i])

    products = []
    current = None
    for row in rows[1:]:
        if not any(str(x).strip() for x in row):
            continue
        if get(row, "SKU管理番号").strip():
            if current is not None:
                current["skus"].append(row)
            continue
        if get(row, "選択肢タイプ").strip():
            if current is not None:
                current["options"].append(row)
            continue
        if not get(row, "商品管理番号（商品URL）").strip():
            continue
        current = {"item": row, "options": [], "skus": []}
        products.append(current)
    return products


def ni_product_meta(product):
    st = _normal_item
    header = st["header"] or []
    idx = {h: i for i, h in enumerate(header)}
    item = product["item"]

    def get(name):
        i = idx.get(name)
        if i is None or i >= len(item):
            return ""
        return str(item[i])

    item_no = get("商品管理番号（商品URL）").strip()
    colors = [c for c in get("バリエーション1選択肢定義").split("|") if c.strip()]
    sizes = [c for c in get("バリエーション2選択肢定義").split("|") if c.strip()]
    price = get("販売価格").strip()
    if not price:
        for sku in product["skus"]:
            i = idx.get("販売価格")
            if i is not None and i < len(sku) and str(sku[i]).strip():
                price = str(sku[i]).strip()
                break
    base = get("商品画像パス1").strip()
    base_path = base.rsplit("/", 1)[0] if base else "/07985602/%s" % item_no
    local = ni_local_images(item_no)
    return {
        "itemNo": item_no,
        "itemTitle": get("商品名"),
        "catch": get("キャッチコピー"),
        "genreId": get("ジャンルID"),
        "price": price,
        "basePath": base_path,
        "colors": [dict(NI.color_info(c), name=c) for c in colors],
        "colorOrder": ni_load_color_orders().get(item_no, []),
        "sizes": sizes or ["FREE"],
        "skuCount": len(product["skus"]),
        "optionCount": len(product["options"]),
        "imageCount": local["count"],
        "local": local["local"],
        "folder": local["folder"],
    }


def ni_product_spec(meta, product, settings):
    """商品ごとの設定 + 自動割り当て → build() 用 spec"""
    st = _normal_item
    count = int(settings.get("count") or meta["imageCount"] or 0)
    auto = NI.auto_assign(count, len(meta["colors"])) if count else None

    colors = []
    if settings.get("colors"):
        for c in settings["colors"]:
            colors.append(
                {
                    "name": str(c.get("name") or ""),
                    "images": [int(x) for x in (c.get("images") or [])],
                    "skuImage": str(c.get("skuImage") or ""),
                    "code": str(c.get("code") or ""),
                }
            )
    else:
        name_order = meta["colorOrder"] or [c["name"] for c in meta["colors"]]
        byname = {c["name"]: c for c in meta["colors"]}
        for i, name in enumerate(name_order):
            info = byname.get(name) or dict(NI.color_info(name), name=name)
            colors.append(
                {
                    "name": name,
                    "images": auto["colors"][i] if auto and i < len(auto["colors"]) else [],
                    "skuImage": "",
                    "code": "",
                }
            )

    roles = auto or {"main": None, "all": None, "colorvar": None, "detail": [], "size": None, "white": None}
    images = {
        "main": settings.get("main") or roles["main"],
        "all": settings.get("all") or roles["all"],
        "colorvar": settings.get("colorvar") or roles["colorvar"],
        "detail": settings.get("detail") or roles["detail"],
        "size": settings.get("size") or roles["size"],
        "white": settings.get("white") or roles["white"],
        "all_numbers": list(range(1, count + 1)),
    }
    return {
        "header": st["header"],
        "item_row": product["item"],
        "source_rows": [product["item"]] + product["options"] + product["skus"],
        "item_no": meta["itemNo"],
        "base_path": str(settings.get("basePath") or meta["basePath"]),
        "image_url": str(settings.get("imageUrl") or NI_IMAGE_URL_DEFAULT),
        "images": images,
        "colors": colors,
        "sizes": [str(x) for x in (settings.get("sizes") or meta["sizes"])],
        "price": str(settings.get("price") or meta["price"]),
        "genre_id": str(settings.get("genreId") or meta["genreId"]),
        "material": str(settings.get("material") or ""),
        "jan": str(settings.get("jan") or ""),
        "reserve": str(settings.get("reserve") or "1"),
        "arrival": str(settings.get("arrival") or NI.default_arrival()),
    }


def ni_build(body):
    """CSV内の全商品を生成する（設定がない商品は自動割り当て）"""
    ni_require()
    products = ni_products()
    if not products:
        raise ApiError(400, "先に normal-item のCSVを読み込んでください。")
    settings = body.get("settings") if isinstance(body.get("settings"), dict) else {}

    combined = {"normal": None, "shoplist": None}
    summaries = []
    warnings = []
    built_products = []
    totals = {"products": len(products), "skus": 0, "rows": 0}

    for product in products:
        meta = ni_product_meta(product)
        spec = ni_product_spec(meta, product, settings.get(meta["itemNo"]) or {})
        out = NI.build(spec)
        normal = out["normal"]
        option_count = len(product["options"])
        built_products.append(
            {
                "itemNo": meta["itemNo"],
                "item": normal["rows"][0],
                "options": normal["rows"][1:1 + option_count],
                "skus": normal["rows"][1 + option_count:],
            }
        )
        for key in ("normal", "shoplist"):
            part = out[key]
            if combined[key] is None:
                combined[key] = {"header": list(part["header"]), "rows": list(part["rows"])}
            else:
                combined[key]["rows"].extend(part["rows"])
        summaries.append(
            {
                "itemNo": meta["itemNo"],
                "itemTitle": meta["itemTitle"],
                "colors": [c["name"] for c in spec["colors"]],
                "skuRows": out["summary"]["sku_rows"],
                "images": out["summary"]["item_images"],
                "spImages": out["summary"]["sp_images"],
                "imageCount": len(out["summary"]["item_images_list"]),
                "warnings": out["warnings"],
            }
        )
        warnings.extend("%s: %s" % (meta["itemNo"], w) for w in out["warnings"])
        totals["skus"] += out["summary"]["sku_rows"]
        totals["rows"] += len(normal["rows"]) - 1

    preview = []
    if built_products:
        idx = {h: i for i, h in enumerate(combined["normal"]["header"])}
        for r in built_products[0]["skus"][:12]:
            preview.append(
                {
                    "sku": r[idx["SKU管理番号"]] if "SKU管理番号" in idx else "",
                    "color": r[idx["バリエーション項目選択肢1"]] if "バリエーション項目選択肢1" in idx else "",
                    "size": r[idx["バリエーション項目選択肢2"]] if "バリエーション項目選択肢2" in idx else "",
                    "price": r[idx["販売価格"]] if "販売価格" in idx else "",
                    "skuImage": r[idx["SKU画像パス"]] if "SKU画像パス" in idx else "",
                }
            )

    with NORMAL_ITEM_LOCK:
        _normal_item["built"] = combined
        _normal_item["built_products"] = built_products
        _normal_item["built_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return {
        "ok": True,
        "products": summaries,
        "totals": totals,
        "warnings": warnings,
        "preview": preview,
        "builtAt": _normal_item["built_at"],
    }


def ni_local_images(item_no):
    """ローカルにダウンロード済みの画像から枚数を推定"""
    numbers = []
    folder = None
    if item_no:
        cand = ROOT.joinpath(*NI_LOCAL_IMAGE_DIR) / item_no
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


NI_EXPORT_KINDS = {
    "normal": ("normal", "normal-item"),
    "shoplist": ("shoplist", "normal-item-shopList"),
}


# ---------------------------------------------------------------- 楽天適用（items.upsert）
def ni_apply_status():
    with APPLY_LOCK:
        job = dict(APPLY_JOB)
        job["results"] = list(APPLY_JOB["results"])
    return job


def ni_apply_start():
    if IA is None or DL is None:
        raise ApiError(500, "API適用に必要なモジュールを読み込めませんでした")
    with NORMAL_ITEM_LOCK:
        built = _normal_item.get("built")
        products = [dict(p) for p in (_normal_item.get("built_products") or [])]
        header = (built or {}).get("normal", {}).get("header") or []
    if not built or not products:
        raise ApiError(400, "先に「生成してプレビュー」を実行してください。")
    with APPLY_LOCK:
        if APPLY_JOB["running"]:
            raise ApiError(409, "適用中です。完了をお待ちください。")
        APPLY_JOB.update(
            {
                "running": True,
                "done": 0,
                "total": len(products),
                "ok": 0,
                "failed": 0,
                "results": [],
                "error": None,
                "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "finished_at": None,
            }
        )
    threading.Thread(target=ni_apply_worker, args=(header, products), daemon=True).start()
    return {"ok": True, "total": len(products)}


def ni_apply_worker(header, products):
    results = []
    ok = failed = 0
    try:
        client = DL.Client(TOOL_DIR)
    except DL.ApiError as e:
        with APPLY_LOCK:
            APPLY_JOB.update(
                {"running": False, "error": e.message, "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
            )
        return

    backup_dir = TOOL_DIR / "bak"
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    for index, product in enumerate(products, start=1):
        manage = product["itemNo"]
        try:
            existing = client.get("/items/manage-numbers/%s" % manage, allow_404=True)
            if existing:
                try:
                    backup_dir.mkdir(parents=True, exist_ok=True)
                    (backup_dir / ("%s-%s.json" % (manage, stamp))).write_text(
                        json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                except OSError:
                    pass
            payload = IA.build_payload(header, product["item"], product["options"], product["skus"], existing)
            client.put("/items/manage-numbers/%s" % manage, payload)
            ok += 1
            results.append(
                {"itemNo": manage, "status": "updated" if existing else "created", "message": ""}
            )
        except Exception as e:  # noqa: BLE001
            failed += 1
            results.append(
                {"itemNo": manage, "status": "error", "message": getattr(e, "message", str(e))}
            )
        with APPLY_LOCK:
            APPLY_JOB.update({"done": index, "ok": ok, "failed": failed, "results": list(results)})
        time.sleep(0.4)

    with APPLY_LOCK:
        APPLY_JOB.update(
            {"running": False, "results": list(results), "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        )


# ---------------------------------------------------------------- 保存先フォルダ
def save_to_dir(data: bytes, filename: str, directory):
    """CSVを指定フォルダに直接保存する（空欄ならエラー）。"""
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

    target = target_dir / filename
    tmp = target_dir / (".%s.tmp" % filename)
    try:
        with open(str(tmp), "wb") as f:
            f.write(data)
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
        "filename": filename,
        "size": len(data),
        "message": "保存しました: %s" % target,
    }


def pick_save_folder():
    """macOS のフォルダ選択ダイアログを開く（サーバー側）。"""
    if sys.platform != "darwin":
        raise ApiError(501, "この環境ではフォルダ選択ダイアログを使えません。パスを直接入力してください。")
    script = 'POSIX path of (choose folder with prompt "CSVの保存先フォルダを選択")'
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


def ni_export(kind):
    ni_require()
    if kind not in NI_EXPORT_KINDS:
        raise ApiError(400, "出力種別が不正です。")
    with NORMAL_ITEM_LOCK:
        built = _normal_item.get("built")
        products = list(_normal_item.get("built_products") or [])
    if not built:
        raise ApiError(400, "先にプレビューを実行してください。")
    key, prefix = NI_EXPORT_KINDS[kind]
    payload = NI.write_csv_bytes([built[key]["header"]] + built[key]["rows"])
    if len(products) == 1:
        suffix = products[0]["itemNo"]
    elif products:
        suffix = "all%d" % len(products)
    else:
        suffix = "item"
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    name = "%s_%s_%s.csv" % (prefix, suffix, stamp)
    return payload, name


# ---------------------------------------------------------------- 商品ダウンロード
def dl_require():
    if DL is None:
        raise ApiError(500, "cocomomo_download.py を読み込めませんでした")
    if not DOWNLOAD_TEMPLATE.exists():
        raise ApiError(500, "テンプレートCSVが見つかりません: %s" % rel(DOWNLOAD_TEMPLATE))


def dl_status():
    with DOWNLOAD_LOCK:
        job = {k: v for k, v in DOWNLOAD_JOB.items() if k != "csv"}
        job["results"] = list(DOWNLOAD_JOB["results"])
        job["hasCsv"] = bool(DOWNLOAD_JOB["csv"])
    configured = False
    expires = ""
    source = ""
    if DL is not None:
        try:
            client = DL.Client(TOOL_DIR)
            configured = True
            expires = client.expires
            source = client.source
        except DL.ApiError:
            configured = False
    job.update(
        {
            "configured": configured,
            "expires": expires,
            "source": source,
            "template": rel(DOWNLOAD_TEMPLATE),
            "templateExists": DOWNLOAD_TEMPLATE.exists(),
            "shop": SHOP_LABEL,
        }
    )
    return job


def dl_manage_numbers():
    dl_require()
    try:
        client = DL.Client(TOOL_DIR)
    except DL.ApiError as e:
        raise ApiError(e.status, e.message)
    numbers = client.manage_numbers()
    return {"count": len(numbers), "manages": numbers}


MANAGE_NUMBER_RE = re.compile(r"^[A-Za-z0-9_-]{2,40}$")


def parse_manage_list(raw_items) -> tuple[list[str], int]:
    """リスト（テキスト / ファイル内容）→ 商品管理番号の配列と、除外した件数"""
    manages: list[str] = []
    skipped = 0
    for raw in raw_items or []:
        for line in str(raw).replace(",", "\n").splitlines():
            value = line.strip().strip('"')
            if not value:
                continue
            # 商品管理番号として読めないもの（見出し行・商品名など）は除外
            if not MANAGE_NUMBER_RE.match(value) or not any(ch.isdigit() for ch in value):
                skipped += 1
                continue
            if value not in manages:
                manages.append(value)
    return manages, skipped


def dl_start(body):
    dl_require()
    manages, skipped = parse_manage_list(body.get("manages"))
    if not manages:
        raise ApiError(400, "商品管理番号リストが空です（リストファイルを確認してください）。")
    if len(manages) > 20000:
        raise ApiError(413, "商品数が多すぎます（20,000件まで）。")
    with DOWNLOAD_LOCK:
        if DOWNLOAD_JOB["running"]:
            raise ApiError(409, "ダウンロード中です。完了をお待ちください。")
        DOWNLOAD_JOB.update(
            {
                "running": True,
                "done": 0,
                "total": len(manages),
                "ok": 0,
                "failed": 0,
                "rows": 0,
                "results": [],
                "warnings": (["リスト内の %d 件は商品管理番号として読めないため除外しました" % skipped]
                             if skipped else []),
                "skipped": skipped,
                "error": None,
                "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "finished_at": None,
                "csv": None,
                "filename": None,
            }
        )
    threading.Thread(target=dl_worker, args=(manages,), daemon=True).start()
    return {"ok": True, "total": len(manages), "skipped": skipped}


def dl_worker(manages):
    results = []
    ok = failed = 0
    try:
        header = DL.load_template_header(DOWNLOAD_TEMPLATE)
        client = DL.Client(TOOL_DIR)
    except (DL.ApiError, OSError) as e:
        with DOWNLOAD_LOCK:
            DOWNLOAD_JOB.update(
                {
                    "running": False,
                    "error": getattr(e, "message", str(e)),
                    "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                }
            )
        return

    records = []
    for index, manage in enumerate(manages, start=1):
        try:
            record = DL.render_record(client.item(manage))
            records.append(record)
            ok += 1
            results.append(
                {"manage": manage, "status": "ok", "skus": len(record["skus"]), "message": ""}
            )
        except Exception as e:  # noqa: BLE001
            failed += 1
            message = getattr(e, "message", str(e))
            results.append(
                {"manage": manage, "status": "error", "skus": 0, "message": message}
            )
        with DOWNLOAD_LOCK:
            DOWNLOAD_JOB.update(
                {"done": index, "ok": ok, "failed": failed, "results": list(results)}
            )

    warnings = []
    csv_bytes = None
    filename = None
    row_count = 0
    with DOWNLOAD_LOCK:
        warnings = list(DOWNLOAD_JOB.get("warnings") or [])
    if records:
        try:
            out_header, rows = DL.render_rows(records, header)
            csv_bytes = DL.write_csv(rows)
            row_count = len(rows) - 1
            filename = "normal-item_新品登録用_%s.csv" % datetime.now().strftime("%Y%m%d%H%M%S")
            if len(out_header) != len(header):
                warnings.append(
                    "商品属性が11個を超える商品があるため、列を追加して出力しました（%d列 → %d列）"
                    % (len(header), len(out_header))
                )
        except Exception as e:  # noqa: BLE001
            warnings.append("CSV作成に失敗: %s" % e)

    with DOWNLOAD_LOCK:
        DOWNLOAD_JOB.update(
            {
                "running": False,
                "csv": csv_bytes,
                "filename": filename,
                "rows": row_count,
                "warnings": warnings,
                "results": list(results),
                "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
        )


def dl_export():
    with DOWNLOAD_LOCK:
        csv_bytes = DOWNLOAD_JOB.get("csv")
        filename = DOWNLOAD_JOB.get("filename") or "normal-item_新品登録用.csv"
    if not csv_bytes:
        raise ApiError(400, "先にダウンロードを実行してください。")
    return csv_bytes, filename


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "CocomoAdmin/1.0"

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

    def send_csv(self, payload, name, ctype="text/csv; charset=Shift_JIS"):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Disposition",
            'attachment; filename="item.csv"; filename*=UTF-8\'\'%s' % quote(name),
        )
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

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
        path = urlparse(self.path).path
        query = parse_qs(urlparse(self.path).query)

        if method == "GET":
            if path == "/api/normal-item/state":
                return self.send_json(ni_state_payload())
            if path == "/api/normal-item/apply-status":
                return self.send_json(ni_apply_status())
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
                folder = ROOT.joinpath(*NI_LOCAL_IMAGE_DIR) / item_no
                for ext, ctype in ((".jpg", "image/jpeg"), (".jpeg", "image/jpeg"), (".png", "image/png")):
                    target = folder / ("%d%s" % (number, ext))
                    if target.is_file():
                        return self.send_file(target, ctype)
                return self.send_json({"error": "ローカル画像がありません"}, 404)
            if path == "/api/normal-item/export.csv":
                kind = (query.get("kind") or ["normal"])[0]
                payload, name = ni_export(kind)
                return self.send_csv(payload, name)
            if path == "/api/download/status":
                return self.send_json(dl_status())
            if path == "/api/download/export.csv":
                payload, name = dl_export()
                return self.send_csv(payload, name, "text/csv; charset=utf-8")
            raise ApiError(404, "APIが見つかりません: %s" % path)

        if method == "POST":
            if path == "/api/normal-item/load":
                body = self.read_json()
                if str(body.get("kind") or "csv") == "dir":
                    return self.send_json(ni_load_dir(body))
                return self.send_json(ni_load_csv(body))
            if path == "/api/normal-item/preview":
                return self.send_json(ni_build(self.read_json()))
            if path == "/api/normal-item/color-order":
                return self.send_json(ni_save_color_order(self.read_json()))
            if path == "/api/normal-item/reset":
                with NORMAL_ITEM_LOCK:
                    _normal_item.update(
                        {"csv_name": None, "header": None, "rows": [], "item_row": None,
                         "dir_name": None, "dir_rows": [], "built": None, "built_products": []}
                    )
                return self.send_json({"ok": True, "state": ni_state_payload()})
            if path == "/api/normal-item/apply":
                return self.send_json(ni_apply_start())
            if path == "/api/download/manages":
                return self.send_json(dl_manage_numbers())
            if path == "/api/download/run":
                return self.send_json(dl_start(self.read_json()))
            if path == "/api/save-folder":
                return self.send_json(pick_save_folder())
            if path == "/api/normal-item/save":
                body = self.read_json()
                payload, name = ni_export(str(body.get("kind") or "normal"))
                return self.send_json(save_to_dir(payload, name, body.get("dir")))
            if path == "/api/download/save":
                body = self.read_json()
                payload, name = dl_export()
                return self.send_json(save_to_dir(payload, name, body.get("dir")))
            raise ApiError(404, "APIが見つかりません: %s" % path)

        raise ApiError(404, "APIが見つかりません: %s" % path)

    # ---- verbs
    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/normal-item", "/normal-item.html"):
            try:
                return self.send_file(NORMAL_ITEM_HTML, "text/html; charset=utf-8")
            except OSError:
                return self.send_json({"error": "normal-item.html が見つかりません"}, 500)
        if path in ("/download", "/download.html"):
            try:
                return self.send_file(DOWNLOAD_HTML, "text/html; charset=utf-8")
            except OSError:
                return self.send_json({"error": "download.html が見つかりません"}, 500)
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
    ap = argparse.ArgumentParser(description="COCOMOMO楽天管理ツール（ローカルWebアプリ）")
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-open", action="store_true", help="ブラウザを自動で開かない")
    args = ap.parse_args()

    if NI is None:
        print("[ERROR] script/build-normal-item-csv.py を読み込めません。")
        raise SystemExit(1)

    port = free_port(args.host, args.port)
    url = "http://%s:%d/" % (args.host, port)

    httpd = ThreadingHTTPServer((args.host, port), Handler)
    print("")
    print("  COCOMOMO楽天管理ツール")
    print("  商品登録: %s" % url)
    print("  商品ダウンロード: %sdownload" % url)
    print("  対象: %s" % SHOP_LABEL)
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
