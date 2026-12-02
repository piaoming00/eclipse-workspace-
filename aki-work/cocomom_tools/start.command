#!/bin/bash
# COCOMOMO楽天管理ツールを起動（Mac はダブルクリックで実行可）
set -e
cd "$(dirname "$0")"

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 が見つかりません。Python 3 をインストールしてください。"
  read -r -p "Enter キーで閉じます..."
  exit 1
fi

python3 server.py
