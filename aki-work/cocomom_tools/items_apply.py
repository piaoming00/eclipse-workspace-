#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
生成した normal-item の行（商品行・オプション行・SKU行）から、
RMS Items API（items.upsert = PUT /es/2.0/items/manage-numbers/{manageNumber}）の
リクエストボディを組み立てるモジュール。

- 既存商品がある場合は GET した内容をベースに、CSVで値がある項目だけ上書きする
  （動画・その他API独自項目を壊さないため）
- 新規商品はテンプレートの初期値から組み立てる
"""
from __future__ import annotations

from copy import deepcopy

SEARCH_VISIBILITY = {
    "1": "ALWAYS_VISIBLE",
    "2": "VISIBLE_WHEN_IN_STOCK",
    "0": "HIDDEN",
}
INVENTORY_DISPLAY = {
    "0": "HIDDEN_STOCK",
    "1": "DISPLAY_STOCK",
}
REVIEW_DISPLAY = {
    "2": "SHOP_SETTING",
    "0": "DISABLED",
    "1": "ENABLED",
}
READ_ONLY_KEYS = ("created", "updated", "manageNumber")


def _str(value) -> str:
    return "" if value is None else str(value)


def _to_int(value, default=None):
    text = _str(value).strip()
    if not text:
        return default
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return default


def _to_bool(value, default=None):
    text = _str(value).strip().lower()
    if text in ("1", "true", "yes"):
        return True
    if text in ("0", "false", "no"):
        return False
    return default


def _split(text) -> list[str]:
    return [x.strip() for x in _str(text).split("|") if x.strip()]


def _default_payload() -> dict:
    return {
        "itemType": "NORMAL",
        "productDescription": {"pc": "", "sp": ""},
        "features": {
            "searchVisibility": "ALWAYS_VISIBLE",
            "shopContact": True,
            "review": "SHOP_SETTING",
            "displayManufacturerContents": False,
            "displayNormalCartButton": True,
            "displaySubscriptionCartButton": False,
            "inventoryDisplay": "HIDDEN_STOCK",
            "socialGiftFlag": False,
        },
        "payment": {"taxIncluded": True, "cashOnDeliveryFeeIncluded": False},
        "layout": {
            "itemLayoutId": 1,
            "navigationId": 0,
            "layoutSequenceId": 0,
            "smallDescriptionId": 0,
            "largeDescriptionId": 0,
            "showcaseId": 0,
        },
        "images": [],
        "variantSelectors": [],
        "customizationOptions": [],
        "variants": {},
    }


def build_payload(header, item_row, option_rows, sku_rows, existing=None) -> dict:
    """CSVの行 → items.upsert のリクエストボディ"""
    idx = {h: i for i, h in enumerate(header)}

    def get(row, name):
        i = idx.get(name)
        if i is None or i >= len(row):
            return ""
        return _str(row[i])

    if existing:
        payload = deepcopy(existing)
        for key in READ_ONLY_KEYS:
            payload.pop(key, None)
        if not isinstance(payload.get("features"), dict):
            payload["features"] = _default_payload()["features"]
        if not isinstance(payload.get("payment"), dict):
            payload["payment"] = _default_payload()["payment"]
        if not isinstance(payload.get("layout"), dict):
            payload["layout"] = _default_payload()["layout"]
        payload.setdefault("itemType", "NORMAL")
        if not isinstance(payload.get("productDescription"), dict):
            payload["productDescription"] = {"pc": "", "sp": ""}
    else:
        payload = _default_payload()

    # --- 商品レベル
    if get(item_row, "商品名").strip():
        payload["title"] = get(item_row, "商品名")
    if get(item_row, "キャッチコピー").strip():
        payload["tagline"] = get(item_row, "キャッチコピー")
    if get(item_row, "ジャンルID").strip():
        payload["genreId"] = get(item_row, "ジャンルID").strip()
    if get(item_row, "商品番号").strip():
        payload["itemNumber"] = get(item_row, "商品番号").strip()

    description = payload["productDescription"]
    if get(item_row, "PC用商品説明文").strip():
        description["pc"] = get(item_row, "PC用商品説明文")
    if get(item_row, "スマートフォン用商品説明文").strip():
        description["sp"] = get(item_row, "スマートフォン用商品説明文")
    if get(item_row, "PC用販売説明文").strip():
        payload["salesDescription"] = get(item_row, "PC用販売説明文")

    images = []
    for n in range(1, 21):
        path = get(item_row, "商品画像パス%d" % n).strip()
        if not path:
            continue
        image = {"type": get(item_row, "商品画像タイプ%d" % n).strip() or "CABINET", "location": path}
        alt = get(item_row, "商品画像名（ALT）%d" % n).strip()
        if alt:
            image["alt"] = alt
        images.append(image)
    payload["images"] = images

    white_path = get(item_row, "白背景画像パス").strip()
    if white_path:
        payload["whiteBgImage"] = {
            "type": get(item_row, "白背景画像タイプ").strip() or "CABINET",
            "location": white_path,
        }

    video = get(item_row, "動画").strip()
    if video:
        if video.lstrip().startswith("<"):
            payload["video"] = {"type": "HTML", "parameters": {"value": video}}
        else:
            payload["video"] = {"type": "CABINET", "location": video}

    features = payload["features"]
    value = get(item_row, "サーチ表示").strip()
    if value in SEARCH_VISIBILITY:
        features["searchVisibility"] = SEARCH_VISIBILITY[value]
    value = get(item_row, "在庫表示").strip()
    if value in INVENTORY_DISPLAY:
        features["inventoryDisplay"] = INVENTORY_DISPLAY[value]
    value = get(item_row, "レビュー本文表示").strip()
    if value in REVIEW_DISPLAY:
        features["review"] = REVIEW_DISPLAY[value]
    for column, key in (
        ("注文ボタン", "displayNormalCartButton"),
        ("商品問い合わせボタン", "shopContact"),
        ("メーカー提供情報表示", "displayManufacturerContents"),
        ("定期購入ボタン", "displaySubscriptionCartButton"),
    ):
        flag = _to_bool(get(item_row, column))
        if flag is not None:
            features[key] = flag

    payment = payload["payment"]
    flag = _to_bool(get(item_row, "消費税"))
    if flag is not None:
        payment["taxIncluded"] = flag
    flag = _to_bool(get(item_row, "代引料"))
    if flag is not None:
        payment["cashOnDeliveryFeeIncluded"] = flag

    layout = payload["layout"]
    value = _to_int(get(item_row, "商品情報レイアウト"), None)
    if value is not None:
        layout["itemLayoutId"] = value
    for column, key in (
        ("ヘッダー・フッター・レフトナビ", "navigationId"),
        ("表示項目の並び順", "layoutSequenceId"),
        ("共通説明文（小）", "smallDescriptionId"),
        ("共通説明文（大）", "largeDescriptionId"),
        ("目玉商品", "showcaseId"),
    ):
        raw = get(item_row, column).strip()
        if not raw:
            continue
        layout[key] = 0 if raw == "自動選択" else (_to_int(raw, 0) or 0)

    # --- バリエーション定義
    keys = _split(get(item_row, "バリエーション項目キー定義"))
    names = _split(get(item_row, "バリエーション項目名定義"))
    if keys:
        selectors = []
        for i, key in enumerate(keys):
            if i >= 3:
                break
            values = _split(get(item_row, "バリエーション%d選択肢定義" % (i + 1)))
            selectors.append(
                {
                    "key": key,
                    "displayName": names[i] if i < len(names) and names[i] else key,
                    "values": [{"displayValue": v} for v in values],
                }
            )
        payload["variantSelectors"] = selectors

    # --- 商品オプション
    options = []
    for row in option_rows:
        name = get(row, "商品オプション項目名").strip()
        if not name:
            continue
        selections = []
        for n in range(1, 4):
            value = get(row, "商品オプション選択肢%d" % n).strip()
            if value:
                selections.append({"displayValue": value})
        option_type = get(row, "選択肢タイプ").strip()
        options.append(
            {
                "displayName": name,
                "inputType": "SINGLE_SELECTION" if option_type == "s" else "MULTIPLE_SELECTION",
                "required": _to_bool(get(row, "商品オプション選択必須"), True),
                "selections": selections,
            }
        )
    payload["customizationOptions"] = options

    # --- SKU
    existing_variants = {}
    if existing and isinstance(existing.get("variants"), dict):
        existing_variants = existing["variants"]
    attribute_slots = 0
    while ("商品属性（項目）%d" % (attribute_slots + 1)) in idx:
        attribute_slots += 1

    variants = {}
    for row in sku_rows:
        sku = get(row, "SKU管理番号").strip()
        if not sku:
            continue
        old = existing_variants.get(sku) or {}
        variant = {}

        selector_values = {}
        for n in range(1, 4):
            key = get(row, "バリエーション項目キー%d" % n).strip()
            if key:
                selector_values[key] = get(row, "バリエーション項目選択肢%d" % n).strip()
        variant["selectorValues"] = selector_values
        variant["merchantDefinedSkuId"] = sku

        price = get(row, "販売価格").strip()
        if price:
            variant["standardPrice"] = price
        elif "standardPrice" in old:
            variant["standardPrice"] = old["standardPrice"]

        display_price = get(row, "表示価格").strip()
        if display_price:
            variant["referencePrice"] = {
                "displayType": "REFERENCE_PRICE",
                "type": _to_int(get(row, "二重価格文言管理番号"), 1),
                "value": display_price,
            }
        elif "referencePrice" in old:
            variant["referencePrice"] = deepcopy(old["referencePrice"])

        sku_image = get(row, "SKU画像パス").strip()
        if sku_image:
            variant["images"] = [
                {
                    "type": get(row, "SKU画像タイプ").strip() or "CABINET",
                    "location": sku_image,
                }
            ]
        elif "images" in old:
            variant["images"] = deepcopy(old["images"])

        attributes = []
        for n in range(1, attribute_slots + 1):
            name = get(row, "商品属性（項目）%d" % n).strip()
            if not name:
                continue
            values = _split(get(row, "商品属性（値）%d" % n))
            attribute = {"name": name, "values": values}
            unit = get(row, "商品属性（単位）%d" % n).strip()
            if unit:
                attribute["unit"] = unit
            attributes.append(attribute)
        if attributes:
            variant["attributes"] = attributes
        elif "attributes" in old:
            variant["attributes"] = deepcopy(old["attributes"])

        shipping = {}
        group = get(row, "配送方法セット管理番号").strip()
        if group:
            shipping["shippingMethodGroup"] = group
        elif "shippingMethodGroup" in (old.get("shipping") or {}):
            shipping["shippingMethodGroup"] = old["shipping"]["shippingMethodGroup"]
        postage = _to_bool(get(row, "送料"))
        if postage is not None:
            shipping["postageIncluded"] = postage
        elif "postageIncluded" in (old.get("shipping") or {}):
            shipping["postageIncluded"] = old["shipping"]["postageIncluded"]
        single = _to_int(get(row, "単品配送設定使用"), None)
        if single is not None:
            shipping["singleItemShipping"] = single
        elif "singleItemShipping" in (old.get("shipping") or {}):
            shipping["singleItemShipping"] = old["shipping"]["singleItemShipping"]
        if shipping:
            variant["shipping"] = shipping

        vfeatures = {}
        flag = _to_bool(get(row, "再入荷お知らせボタン"))
        if flag is not None:
            vfeatures["restockNotification"] = flag
        flag = _to_bool(get(row, "のし対応"))
        if flag is not None:
            vfeatures["noshi"] = flag
        if vfeatures:
            variant["features"] = vfeatures
        elif "features" in old:
            variant["features"] = deepcopy(old["features"])

        delivery = _to_int(get(row, "在庫あり時納期管理番号"), None)
        if delivery is not None:
            variant["normalDeliveryDateId"] = delivery
        elif "normalDeliveryDateId" in old:
            variant["normalDeliveryDateId"] = old["normalDeliveryDateId"]

        flag = _to_bool(get(row, "在庫戻しフラグ"))
        if flag is not None:
            variant["restockOnCancel"] = flag
        flag = _to_bool(get(row, "在庫切れ時の注文受付"))
        if flag is not None:
            variant["backOrderFlag"] = flag

        reason = _to_int(get(row, "カタログIDなしの理由"), None)
        if reason is not None:
            variant["articleNumber"] = {"exemptionReason": reason}
        elif "articleNumber" in old:
            variant["articleNumber"] = deepcopy(old["articleNumber"])

        if "hidden" in old:
            variant["hidden"] = old["hidden"]

        variants[sku] = variant
    payload["variants"] = variants

    return payload


def split_rows(header, item_row, source_rows):
    """CSVの商品行＋全データ行 → 商品ごとの（商品行・オプション行・SKU行）"""
    idx = {h: i for i, h in enumerate(header)}

    def get(row, name):
        i = idx.get(name)
        if i is None or i >= len(row):
            return ""
        return _str(row[i])

    option_rows = []
    sku_rows = []
    for row in source_rows:
        if row is item_row:
            continue
        if get(row, "SKU管理番号").strip():
            sku_rows.append(row)
        elif get(row, "選択肢タイプ").strip():
            option_rows.append(row)
    return {"item": item_row, "options": option_rows, "skus": sku_rows}
