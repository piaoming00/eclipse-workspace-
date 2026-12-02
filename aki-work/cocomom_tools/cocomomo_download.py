#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
COCOMOMO（楽天店舗 sljapan1）の商品情報を RMS API から取得し、
`normal-item_新品登録用.csv` と同じ列のCSVに変換するモジュール。

- 商品番号リスト: items.search で取得（hits=100 のページング）
- 商品の全項目: items.get（GET /es/2.0/items/manage-numbers/{商品管理番号}）

認証情報は環境変数 COCOMO_SERVICE_SECRET / COCOMO_LICENSE_KEY、
または **cocomom_tools 直下の cocomo-api.json**（`cocomomo-api.json` も可）から読む。
aki_tools 側のファイルは参照しない（ツールごとにAPIキーを分離する）。
"""
from __future__ import annotations

import base64
import csv
import io
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

RMS_API = "https://api.rms.rakuten.co.jp/es/2.0"
SHOP = "sljapan1"
USER_AGENT = "cocomomo-tool/1.0"
SEARCH_HITS = 100
REQUEST_INTERVAL = 0.35  # 秒（APIのQPS制限対策）

SEARCH_VISIBILITY = {
    "ALWAYS_VISIBLE": "1",
    "VISIBLE_WHEN_IN_STOCK": "2",
    "HIDDEN": "0",
    "NOT_VISIBLE": "0",
}
INVENTORY_DISPLAY = {
    "HIDDEN_STOCK": "0",
    "DISPLAY_STOCK": "1",
    "SHOW_STOCK": "1",
}
REVIEW_DISPLAY = {
    "SHOP_SETTING": "2",
    "DISABLED": "0",
    "ENABLED": "1",
}
LAYOUT_AUTO = "自動選択"


class ApiError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.message = message
        self.status = status


# ---------------------------------------------------------------- 認証
def credential_paths(tool_dir: Path):
    """cocomom_tools 直下のAPIキーファイルのみを使う（aki_tools は参照しない）"""
    return [
        Path(tool_dir) / "cocomo-api.json",
        Path(tool_dir) / "cocomomo-api.json",
    ]


def load_credentials(tool_dir: Path):
    service_secret = os.environ.get("COCOMO_SERVICE_SECRET", "").strip()
    license_key = os.environ.get("COCOMO_LICENSE_KEY", "").strip()
    expires = ""
    source = "env"
    if not (service_secret and license_key):
        source = "none"
        for path in credential_paths(tool_dir):
            if not path.exists():
                continue
            try:
                cfg = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            service_secret = str(cfg.get("serviceSecret") or "").strip()
            license_key = str(cfg.get("licenseKey") or "").strip()
            expires = str(cfg.get("expires") or "").strip()
            source = str(path)
            break
    return service_secret, license_key, expires, source


def _auth_token(service_secret: str, license_key: str) -> str:
    return base64.b64encode(
        (service_secret + ":" + license_key).encode("utf-8")
    ).decode("ascii")


def _error_text(raw: bytes, status: int) -> str:
    try:
        doc = json.loads(raw.decode("utf-8"))
        errors = doc.get("errors") or []
        if errors:
            parts = []
            for error in errors[:3]:
                message = str(error.get("message") or error.get("code") or "")
                path = str((error.get("metadata") or {}).get("propertyPath") or "")
                parts.append((path + ": " if path else "") + message)
            return " / ".join(parts)
    except (UnicodeDecodeError, ValueError):
        pass
    return "HTTP %s" % status


class Client:
    """RMS API クライアント（読み取りのみ）"""

    def __init__(self, tool_dir: Path):
        self.service_secret, self.license_key, self.expires, self.source = load_credentials(tool_dir)
        if not (self.service_secret and self.license_key):
            raise ApiError(
                "COCOMOMOのAPIキーが設定されていません。"
                "cocomom_tools/cocomo-api.json に serviceSecret / licenseKey を設定してください。",
                400,
            )
        self.token = _auth_token(self.service_secret, self.license_key)

    def get(self, path: str, params: dict | None = None, allow_404: bool = False):
        url = RMS_API + path
        if params:
            from urllib.parse import urlencode

            url += "?" + urlencode(params)
        headers = {
            "Authorization": "ESA " + self.token,
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        last = None
        for attempt in range(4):
            try:
                request = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(request, timeout=30) as response:
                    return json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                body = e.read(4096)
                if e.code == 429 and attempt < 3:
                    time.sleep(1.5 + attempt)
                    continue
                if e.code == 404 and allow_404:
                    return None
                message = _error_text(body, e.code)
                if e.code == 401:
                    message = "認証に失敗しました（serviceSecret / licenseKey を確認してください）"
                elif e.code == 403:
                    message = "APIの利用権限がありません（ライセンスを確認してください）"
                elif e.code == 404:
                    message = "商品が見つかりません（削除済みの可能性）"
                elif e.code == 429:
                    message = "APIの回数制限（QPS）に達しました。少し待って再実行してください。"
                last = message
                if e.code < 500:
                    raise ApiError(message, 400)
            except ApiError:
                raise
            except Exception as e:  # noqa: BLE001
                last = "楽天APIに接続できません: %s" % e
                time.sleep(1.0 + attempt)
        raise ApiError(last or "楽天APIから応答がありませんでした。")

    def put(self, path: str, body: dict):
        """items.upsert（PUT /items/manage-numbers/{manageNumber}）"""
        url = RMS_API + path
        headers = {
            "Authorization": "ESA " + self.token,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        last = None
        for attempt in range(4):
            try:
                request = urllib.request.Request(url, headers=headers, method="PUT", data=data)
                with urllib.request.urlopen(request, timeout=60) as response:
                    raw = response.read()
                    return {
                        "status": getattr(response, "status", 200),
                        "body": json.loads(raw.decode("utf-8")) if raw.strip() else None,
                    }
            except urllib.error.HTTPError as e:
                raw = e.read(4096)
                if e.code == 429 and attempt < 3:
                    time.sleep(1.5 + attempt)
                    continue
                message = _error_text(raw, e.code)
                if e.code == 401:
                    message = "認証に失敗しました（serviceSecret / licenseKey を確認してください）"
                elif e.code == 403:
                    message = "APIの利用権限がありません（ライセンスを確認してください）"
                elif e.code == 429:
                    message = "APIの回数制限（QPS）に達しました。少し待って再実行してください。"
                last = message
                if e.code < 500:
                    raise ApiError(message, 400)
            except ApiError:
                raise
            except Exception as e:  # noqa: BLE001
                last = "楽天APIに接続できません: %s" % e
                time.sleep(1.0 + attempt)
        raise ApiError(last or "楽天APIから応答がありませんでした。")

    def manage_numbers(self) -> list[str]:
        """全商品の商品管理番号を API から取得する"""
        numbers: list[str] = []
        offset = 0
        while True:
            doc = self.get("/items/search", {"offset": offset, "hits": SEARCH_HITS})
            results = doc.get("results") or []
            for res in results:
                item = (res or {}).get("item") or {}
                manage = str(item.get("manageNumber") or "").strip()
                if manage and manage not in numbers:
                    numbers.append(manage)
            offset += len(results)
            num_found = int(doc.get("numFound") or 0)
            if not results or offset >= num_found:
                break
            time.sleep(REQUEST_INTERVAL)
        return numbers

    def item(self, manage: str) -> dict:
        """商品の全項目を取得する"""
        doc = self.get("/items/manage-numbers/%s" % manage)
        time.sleep(REQUEST_INTERVAL)
        return doc


# ---------------------------------------------------------------- 変換
def _s(value) -> str:
    return "" if value is None else str(value)


def _flag(value) -> str:
    if value is True:
        return "1"
    if value is False:
        return "0"
    return ""


def _layout(value) -> str:
    text = _s(value)
    if text in ("", "0"):
        return LAYOUT_AUTO
    return text


def render_record(detail: dict) -> dict:
    """items.get のレスポンス → テンプレートの行データ（列名 → 値）"""
    item: dict[str, str] = {}
    features = detail.get("features") or {}
    payment = detail.get("payment") or {}
    layout = detail.get("layout") or {}
    description = detail.get("productDescription") or {}

    item["商品管理番号（商品URL）"] = _s(detail.get("manageNumber"))
    item["商品番号"] = _s(detail.get("itemNumber"))
    item["商品名"] = _s(detail.get("title"))
    item["サーチ表示"] = SEARCH_VISIBILITY.get(_s(features.get("searchVisibility")), "")
    item["消費税"] = _flag(payment.get("taxIncluded"))
    item["注文ボタン"] = _flag(features.get("displayNormalCartButton"))
    item["商品問い合わせボタン"] = _flag(features.get("shopContact"))
    item["在庫表示"] = INVENTORY_DISPLAY.get(_s(features.get("inventoryDisplay")), "")
    item["代引料"] = _flag(payment.get("cashOnDeliveryFeeIncluded"))
    item["ジャンルID"] = _s(detail.get("genreId"))
    item["キャッチコピー"] = _s(detail.get("tagline"))
    item["PC用商品説明文"] = _s(description.get("pc"))
    item["スマートフォン用商品説明文"] = _s(description.get("sp"))
    item["PC用販売説明文"] = _s(detail.get("salesDescription"))

    images = detail.get("images") or []
    for n in range(1, 21):
        image = images[n - 1] if len(images) >= n else {}
        item["商品画像タイプ%d" % n] = _s(image.get("type"))
        item["商品画像パス%d" % n] = _s(image.get("location"))
        item["商品画像名（ALT）%d" % n] = _s(image.get("alt"))

    video = detail.get("video") or {}
    video_type = _s(video.get("type"))
    if video_type == "HTML":
        item["動画"] = _s((video.get("parameters") or {}).get("value"))
    elif video_type == "CABINET":
        item["動画"] = _s(video.get("location"))
    else:
        item["動画"] = ""

    white = detail.get("whiteBgImage") or {}
    item["白背景画像タイプ"] = _s(white.get("type"))
    item["白背景画像パス"] = _s(white.get("location"))
    item["商品情報レイアウト"] = _s(layout.get("itemLayoutId"))
    item["ヘッダー・フッター・レフトナビ"] = _layout(layout.get("navigationId"))
    item["表示項目の並び順"] = _layout(layout.get("layoutSequenceId"))
    item["共通説明文（小）"] = _layout(layout.get("smallDescriptionId"))
    item["共通説明文（大）"] = _layout(layout.get("largeDescriptionId"))
    item["目玉商品"] = _layout(layout.get("showcaseId"))
    item["レビュー本文表示"] = REVIEW_DISPLAY.get(_s(features.get("review")), "")
    item["メーカー提供情報表示"] = _flag(features.get("displayManufacturerContents"))
    item["定期購入ボタン"] = _flag(features.get("displaySubscriptionCartButton"))

    selectors = detail.get("variantSelectors") or []
    keys = [_s(s.get("key")) for s in selectors]
    item["バリエーション項目キー定義"] = "|".join(keys)
    item["バリエーション項目名定義"] = "|".join(_s(s.get("displayName")) for s in selectors)
    for n in range(1, 4):
        selector = selectors[n - 1] if len(selectors) >= n else None
        values = (selector or {}).get("values") or []
        item["バリエーション%d選択肢定義" % n] = (
            "|".join(_s(v.get("displayValue")) for v in values) if selector else ""
        )

    options = []
    for option in detail.get("customizationOptions") or []:
        selections = option.get("selections") or []
        row = {
            "選択肢タイプ": "c" if _s(option.get("inputType")) == "MULTIPLE_SELECTION" else "s",
            "商品オプション項目名": _s(option.get("displayName")),
            "商品オプション選択必須": "1" if option.get("required") else "0",
        }
        for n in range(1, 4):
            row["商品オプション選択肢%d" % n] = (
                _s(selections[n - 1].get("displayValue")) if len(selections) >= n else ""
            )
        options.append(row)

    # SKU（バリエーション選択肢の並び順にそろえる）
    order = {key: {} for key in keys}
    for selector in selectors:
        key = _s(selector.get("key"))
        order[key] = {
            _s(v.get("displayValue")): i for i, v in enumerate(selector.get("values") or [])
        }

    def sku_order(pair):
        _, variant = pair
        values = variant.get("selectorValues") or {}
        return tuple(order.get(key, {}).get(_s(values.get(key)), 9999) for key in keys)

    skus = []
    variants = detail.get("variants") or {}
    for sku_id, variant in sorted(variants.items(), key=sku_order):
        values = variant.get("selectorValues") or {}
        row: dict[str, object] = {}
        sku_no = _s(variant.get("merchantDefinedSkuId") or sku_id)
        row["SKU管理番号"] = sku_no
        row["システム連携用SKU番号"] = sku_no
        for n in range(1, 4):
            selector = selectors[n - 1] if len(selectors) >= n else None
            key = _s((selector or {}).get("key"))
            row["バリエーション項目キー%d" % n] = key if selector else ""
            row["バリエーション項目選択肢%d" % n] = _s(values.get(key)) if selector else ""

        row["販売価格"] = _s(variant.get("standardPrice"))
        reference = variant.get("referencePrice") or {}
        row["表示価格"] = _s(reference.get("value") or variant.get("standardPrice"))
        row["二重価格文言管理番号"] = _s(reference.get("type"))

        vfeatures = variant.get("features") or {}
        row["再入荷お知らせボタン"] = _flag(vfeatures.get("restockNotification"))
        row["のし対応"] = _flag(vfeatures.get("noshi"))
        row["在庫戻しフラグ"] = _flag(variant.get("restockOnCancel"))
        row["在庫切れ時の注文受付"] = _flag(variant.get("backOrderFlag"))
        row["在庫あり時納期管理番号"] = _s(variant.get("normalDeliveryDateId"))

        shipping = variant.get("shipping") or {}
        row["配送方法セット管理番号"] = _s(shipping.get("shippingMethodGroup"))
        row["送料"] = _flag(shipping.get("postageIncluded"))
        row["単品配送設定使用"] = _s(shipping.get("singleItemShipping"))
        row["カタログIDなしの理由"] = _s((variant.get("articleNumber") or {}).get("exemptionReason"))

        images = variant.get("images") or []
        if images:
            row["SKU画像タイプ"] = _s(images[0].get("type"))
            row["SKU画像パス"] = _s(images[0].get("location"))

        attributes = []
        for attribute in variant.get("attributes") or []:
            attributes.append(
                {
                    "name": _s(attribute.get("name")),
                    "value": "|".join(_s(v) for v in (attribute.get("values") or [])),
                    "unit": _s(attribute.get("unit")),
                }
            )
        row["_attributes"] = attributes
        skus.append(row)

    return {"item": item, "options": options, "skus": skus}


def render_rows(records: list[dict], header: list[str]):
    """レコード → CSV行。商品属性が11個を超える場合は列を追加して全件残す。"""
    max_attributes = 0
    for record in records:
        for sku in record["skus"]:
            max_attributes = max(max_attributes, len(sku.get("_attributes") or []))

    out_header = list(header)
    existing = sum(1 for h in out_header if h.startswith("商品属性（項目）"))
    if max_attributes > existing:
        for n in range(existing + 1, max_attributes + 1):
            out_header += [
                "商品属性（項目）%d" % n,
                "商品属性（値）%d" % n,
                "商品属性（単位）%d" % n,
            ]

    index = {h: i for i, h in enumerate(out_header)}
    rows = [out_header]
    for record in records:
        manage = record["item"].get("商品管理番号（商品URL）", "")
        item_row = [""] * len(out_header)
        for name, value in record["item"].items():
            if name in index:
                item_row[index[name]] = value
        rows.append(item_row)
        for option in record["options"]:
            row = [""] * len(out_header)
            row[index["商品管理番号（商品URL）"]] = manage
            for name, value in option.items():
                if name in index:
                    row[index[name]] = value
            rows.append(row)
        for sku in record["skus"]:
            row = [""] * len(out_header)
            row[index["商品管理番号（商品URL）"]] = manage
            for name, value in sku.items():
                if name.startswith("_"):
                    continue
                if name in index:
                    row[index[name]] = str(value)
            for n, attribute in enumerate(sku.get("_attributes") or [], start=1):
                for prefix, key in (("項目", "name"), ("値", "value"), ("単位", "unit")):
                    column = "商品属性（%s）%d" % (prefix, n)
                    if column in index:
                        row[index[column]] = attribute.get(key) or ""
            rows.append(row)
    return out_header, rows


def write_csv(rows: list[list[str]]) -> bytes:
    """UTF-8（BOM付き）/ CRLF / 必要時のみクォート（元テンプレートと同じ形）"""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8-sig")


def load_template_header(template: Path) -> list[str]:
    raw = Path(template).read_bytes()
    for encoding in ("utf-8-sig", "cp932", "utf-8"):
        try:
            text = raw.decode(encoding)
            rows = list(csv.reader(io.StringIO(text)))
            if rows and rows[0]:
                return rows[0]
        except (UnicodeDecodeError, ValueError):
            continue
    raise ApiError("テンプレートCSVのヘッダーを読み取れません: %s" % template, 500)
