# AKI楽天管理ツール（ローカルWebアプリ）

aki-select 店舗の運用に使うローカルWebツールです。
「カテゴリ編集ツール」「COCOMOMO画像ダウンロードツール」「商品編集ツール」の3つを収録しています。
Python 標準ライブラリ + `openpyxl` だけで動きます（追加インストール不要）。

## 収録ツール

| ツール | URL | 内容 |
|---|---|---|
| カテゴリ編集ツール | `/` | category.xlsx と RMS のカテゴリCSVを読み込んで、カテゴリ変換の確認〜書き出しまで行う |
| COCOMOMO画像ダウンロードツール | `/image` | COCOMOMO（sljapan1）の商品画像を一括ダウンロード |
| 商品編集ツール | `/item-edit` | RMS API で商品を取得し、商品名のクーポン表記を差し替え |

## 起動

```bash
cd /Users/mingpiao/Downloads/eclipse-workspace/aki-work
python3 aki_tool/server.py
```

ブラウザが自動で開きます（`http://127.0.0.1:8765/`）。
COCOMOMO画像ダウンロードは `http://127.0.0.1:8765/image` です。
Mac では `start.command` をダブルクリックしても起動できます。

| オプション | 説明 |
|---|---|
| `--port 8800` | ポートを変更（使用中なら自動で次の空きポート） |
| `--no-open` | ブラウザを自動で開かない |
| `--data-dir PATH` | 対象フォルダを変更（テスト用） |

停止はターミナルで `Ctrl+C`。

`category/` にファイルが無くても起動できます（未読み込み状態で表示され、画面から読み込めます）。

## カテゴリ編集ツールの基本の流れ

1. **① カテゴリ対応表**：`category.xlsx` を読み込む（`category/category.xlsx` があれば起動時に自動表示）
2. **② 商品カテゴリ**：`商品一覧`（item-cat_aki.csv）と `COCOMOMO`（item-cat_cocomomo.csv）を読み込む
3. **③ 展開プレビュー**：カテゴリ変換結果を確認 → 適用 または 展開結果CSVをダウンロード

## 保存先フォルダ

画面上部の **保存先** で、ダウンロード（xlsx / 展開結果CSV / レポートCSV）の保存先を指定できます。

- `フォルダを選択`：macOS のフォルダ選択ダイアログで指定
- 入力欄にパスを直接入力してもOK（例：`~/Desktop/aki-category`）
- 指定したフォルダが無ければ自動作成
- 指定したフォルダへ**直接保存**され、保存後にパスが表示されます
- **解除**すると通常のブラウザダウンロードに戻ります
- 設定はブラウザ（localStorage）に保存され、次回起動時も使えます
- フォルダ選択ダイアログは macOS のみ。それ以外はパスを直接入力してください

## 商品Category一覧（item-cat.csv）（API）

② 商品カテゴリ タブの **「商品Category一覧（item-cat.csv）」** と **「COCOMOMO商品Category一覧（item-cat.csv）」** から、RMS API で商品カテゴリ割当（カテゴリ一括登録CSV相当）を取得できます。

- **APIから取得**：楽天 RMS API 2.0 の「ショップカテゴリツリー」と「商品検索（カテゴリID絞り込み）」を組み合わせて item-cat.csv を再構成
- 表示項目：商品管理番号 / 商品名 / 表示先カテゴリ / 優先度 / URL
- 商品番号・商品名・カテゴリで絞り込み
- **item-cat.csvダウンロード**：cp932 / CRLF の RMS カテゴリ一括登録CSV形式
  - `コントロールカラム, 商品管理番号（商品URL）, 商品名, 表示先カテゴリ, 優先度, URL, 1ページ複数形式`
  - 「保存先フォルダ」を指定している場合はそのフォルダへ直接保存
- 取得結果は5分間キャッシュ（連続クリックでのAPI制限を回避）
- 取得には数十秒〜数分かかります（カテゴリごとに商品検索を行うため。COCOMOMOは商品数が多いため数分）

> **優先度について**：RMS API は商品ごとのカテゴリ優先度を返さないため、ダウンロードした item-cat.csv の優先度はすべて「1」になります。
> 表示順が必要な場合は、アップロード前に RMS 側で優先度を調整してください。

### APIキーの設定

店舗ごとに設定ファイルを分けます（いずれも Git管理外）。

| 店舗 | ファイル | 環境変数 |
|---|---|---|
| aki-select | `aki_tool/rakuten-api.json` | `RAKUTEN_SERVICE_SECRET` / `RAKUTEN_LICENSE_KEY` |
| COCOMOMO（sljapan1） | `aki_tool/cocomo-api.json` | `COCOMO_SERVICE_SECRET` / `COCOMO_LICENSE_KEY` |

```json
{
  "serviceSecret": "SP…",
  "licenseKey": "SL…",
  "expires": "2027-02-25"
}
```

- 環境変数（上記）でも指定可能（環境変数が優先）
- 画面には「APIキー設定済み」とライセンス期限のみ表示（キー自体は表示しません）
- 401 / 403 / 429（QPS制限）は画面にエラーメッセージを表示

## 画面と操作

### ① カテゴリ対応表
`category.xlsx` を読み込んで表示します。

- **category.xlsx の読み込み**：`xlsxを読み込む` または行へのドラッグ＆ドロップ
  - `カテゴリ` シートの `NO.` / `表示先カテゴリ` / `カテゴリ(COCOMOMO)` / `カテゴリ(AKI)` を読み取り
  - 読み込んだ内容はメモリ上に保持（元の xlsx は書き換えない）
  - `解除` で `category/category.xlsx` に戻る
- セルを直接編集 → **対応表を保存**（読み込み中は **対応表を反映**）
  - 画面から読み込んだ xlsx：メモリ上の対応表を更新 → **xlsxダウンロード** で保存
  - ツールのファイル：`bak/category.bak-*.xlsx` を作成して上書き保存
- **+ 行を追加** / 各行の **削除**
- カテゴリ名・IDで絞り込み
- NO. は保存時に 1 から振り直し
- 入力チェック（空欄・10桁でないID・カテゴリ名/COCOMOMO IDの重複）でエラー表示

階層の区切りは `¥` / `\` のどちらでも可（比較時に正規化されます）。

### ② 商品カテゴリ
読み込んだ `item-cat_aki.csv` の商品ごとに、現在の AKI カテゴリと COCOMOMO 側の割当を並べて表示します。

- **CSVファイルの読み込み**：`商品一覧`（item-cat_aki.csv）と `COCOMOMO`（item-cat_cocomomo.csv）を画面から読み込み可能
  - `ファイルを選択` またはドラッグ＆ドロップ（自動判定）
  - cp932 / UTF-8 自動判定、32MBまで
  - 読み込んだ内容はメモリ上に保持（ファイル自体は書き換えない）
  - `解除` で `category/` のファイルに戻る
- 商品番号・商品名・カテゴリ名で検索
- カテゴリ変換の結果（追加 / 優先度変更 / 削除）は ③ のプレビューで確認
- 状態バッジ
  - **変更なし** … 既に同じカテゴリ・優先度
  - **追加** … 適用すると増える
  - **優先度変更** … 優先度が COCOMOMO 側の値に変わる
  - **削除** … 適用すると `item-cat_aki.csv` から消える
  - **対応表に無し** … 変換先が無く除外される

### ③ 展開プレビュー（カテゴリ変換）
COCOMOMO のカテゴリ割当を AKI に展開（カテゴリ変換）した結果を、**書き込みなし**で確認します。

- 出力行数 / 商品数 / カテゴリ数 / 追加 / 統合 / 削除 / 優先度変更 / 対応表に無し
- 展開例（`sa10886`）
- 対応表に無く除外したカテゴリ
- レポート（区分で絞り込み・検索・CSVダウンロード）
  - **行ごとのチェックボックス**で適用対象の商品を選択（同じ商品の行はすべて連動）
  - レポート見出しのチェックで**表示中の商品を全選択/解除**
  - 選択中の商品数を「適用対象 N商品」バッジで表示
- 問題が無ければ **item-cat_aki.csv に適用**（全商品・ファイル上書き）
- **選択をAPIで適用**：チェックした商品だけを対象に実行
  1. **CategoryAPI 2.0**（`GET /categories/shop-category-trees/category-set-ids/0`）で対象カテゴリIDの存在を確認
  2. **`category.shop-categories.update`**（`PUT/POST /categories/shop-categories/{categoryId}`、body に `categorySetId` / `title` / `items[]`）でカテゴリ単位に商品割当を更新
  3. 更新できない場合は選択分のカテゴリCSV（`category/item-cat_selected-*.csv`）を保存
  - そのCSVを RMS の「カテゴリ一括登録」からアップロードしてください
- 保存先フォルダを指定している場合は、ダウンロードボタンでそのフォルダへ直接保存

## データファイルの自動検出

`category/` に既定ファイル名が無い場合は、日付付きの最新ファイルを自動で使います。

| 既定 | 代替（最新） |
|---|---|
| `category/item-cat_aki.csv` | `category/item-cat-*.csv`（例: `item-cat-20261130.csv`） |
| `category/item-cat_cocomomo.csv` | `category/item-cat_cocomomo-*.csv` |

## 適用時の安全策

- 上書き前に `bak/item-cat_aki.bak-YYYYMMDDHHMMSS.csv` を自動作成
- 出力は RMS と同じ **cp932 / CRLF / データ行は全項目クォート**
- レポート `report-item-cat-aki-expand.csv`（UTF-8 BOM）も同時更新
- 検証NG（URL不正・重複）の場合は適用を中止
- 同じ状態で再実行しても増えない（冪等）
- 画面から読み込んだCSVを使っている場合も、`適用` の書き出し先は `category/item-cat_aki.csv`
  - 読み込んだ元ファイルは変更されない。手元に戻すときは **展開結果CSV** ボタンでダウンロード
- 画面から読み込んだ category.xlsx の編集内容は、**xlsxダウンロード** で保存
- 再起動すると読み込みは解除され、`category/` のファイルに戻る（ファイルが無ければ未読み込み表示）

## COCOMOMO画像ダウンロードツール

`/image` で開く画面から、COCOMOMO（sljapan1）の商品画像を一括ダウンロードします。

- 商品コードを1行に1つ入力（または txt / CSV ファイルを読み込み）
- 商品ページのHTML解析＋命名規則の総当たり＋連番展開で画像URLを漏れなく収集
- 保存先は既定で `img/aki01/akipop/`（実際は `img/aki01/akipop/sljapan1/{コード}/` に保存）
- 同時実行数（1〜10）・「フォルダ総当たりのみ」を指定可
- 進捗と結果（保存 / スキップ / 失敗 / 未取得）を画面に表示

処理ロジックは `script/download-item-images-sljapan1.py` をそのまま読み込んで使います。

## 商品編集ツール

`/item-edit` で開く画面から、RMS API（`items.patch`）で商品を編集します。
タブで **① 商品名編集** と **② 商品価格編集** に分かれています。

### ① 商品名編集（商品名クーポン表記 差し替え）

- RMS API（商品検索）から全商品の商品名・管理番号を取得
- `items/02.AKI単価設定.xlsx`（F2=日付, F4=OFF率, M列=単価）を参照
- `【日付！クーポンで単価円, OFF%OFF】` を単価表の値に差し替え（255byte切り詰め）
- 日付は既定で本日（変更可）・形式（full / preserve）・複数SKU時の単価（min / max / first / closest）・OUTLET維持を指定可
- 単価表（02.AKI単価設定.xlsx）はファイル選択で差し替え可能（未選択なら既定ファイル）
- プレビュー（変更前 → 変更後）を確認し、**適用**（APIで反映）または差し替え後CSVをダウンロード

### ② 商品価格編集（K列）

- `items/02.AKI単価設定.xlsx` の **K列**（店舗通常価格）を商品価格に適用
- 現在価格（API の `variants.*.standardPrice`）と比較して差分を表示
- **適用** で API 反映、または CSV ダウンロード

> **適用について**：`items.patch`（`PATCH /es/2.0/items/manage-numbers/{manageNumber}`）で部分更新します。
> - 商品名: `{"title": "..."}`
> - 商品価格: `{"variants": {"<SKU管理番号>": {"standardPrice": "7500"}}}`（価格は**文字列**）
>
> 含めた項目だけが更新されるため、他の項目は変更されません。成功時は 204 No Content を返します。
> 価格は SKU 単位の項目のため、対象 SKU 全てに同じ価格を設定します。

処理ロジックは `script/edit-item-name-coupon.py` をそのまま読み込んで使います。

## ファイル構成

```
aki_tool/                         AKI楽天管理ツール（このツール）
├── server.py                ローカルサーバー（API + ファイル入出力）
├── index.html               カテゴリ編集ツール画面（HTML/CSS/JS）
├── image.html               COCOMOMO画像ダウンロードツール画面（HTML/CSS/JS）
├── item-edit.html           商品編集ツール画面（HTML/CSS/JS）
├── start.command            Mac用 起動スクリプト
├── rakuten-api.json         APIキー設定（Git管理外・0600）
├── .gitignore
└── README.md

category/                   カテゴリデータ（このツールが読み書きする）
├── category.xlsx                カテゴリ対応表（このツールで編集）
├── item-cat_aki.csv             更新対象（RMSカテゴリCSV）
├── item-cat_cocomomo.csv        カテゴリ割当の正
├── report-item-cat-aki-expand.csv
└── bak/                         自動バックアップ
```

変換ロジックは `script/expand-item-cat-aki-categories.py` をそのまま読み込んで使うため、
CLI と画面で結果が変わりません。
画像ダウンロードロジックは `script/download-item-images-sljapan1.py` をそのまま利用します。

## 注意

- 起動時に `category.xlsx` / `item-cat_aki.csv` / `item-cat_cocomomo.csv` が無い場合は「未読み込み」で表示されます。画面から読み込んでください。
- `category.xlsx` を Excel で開いたまま保存すると、このツールの変更と衝突します。同時に開かないでください。
- `item-cat_aki.csv` を Excel で開いて保存し直すと文字コード・クォートが変わるため、編集はこのツール経由で行ってください。
- ブラウザは `127.0.0.1` のみで待ち受けます（外部公開されません）。
