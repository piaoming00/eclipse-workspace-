#!/usr/bin/env bash
# =============================================================
# aki-select.jp を S3 + CloudFront へデプロイ（blog のみ）
#   blog/2026/aki-blog.html  -> https://aki-select.jp/index.html（ブログ初期画面）
#                              同時に旧URL /aki-blog.html は / へのリダイレクトに
#   blog/2026/aki-blog-cat-*.html -> https://aki-select.jp/<name>.html
#   blog/2026/sitemap.xml    -> https://aki-select.jp/sitemap.xml
#   blog/404.html            -> /404.html（CloudFront の 403/404 に割当）
#   blog/robots.txt          -> /robots.txt
#
# 使い方:
#   ./script/deploy-aki-select-site.sh status  # 現在の構成を確認
#   ./script/deploy-aki-select-site.sh infra   # S3/ACM/CloudFront/Route53 作成（初回のみ）
#   ./script/deploy-aki-select-site.sh site    # ファイル同期＋キャッシュ無効化（毎回）
#
# 前提: aws cli 認証済み（aws sts get-caller-identity が通ること）
#   権限: s3:*, cloudfront:*, acm:*, route53:*, sts:GetCallerIdentity
# =============================================================
set -euo pipefail

DOMAIN="aki-select.jp"
WWW_DOMAIN="www.aki-select.jp"
BUCKET="aki-select-jp-site"
REGION="ap-northeast-1"
CF_REGION="us-east-1"
PRICE_CLASS="PriceClass_200"        # 日本配信には 200 以上が必要
CF_HOSTED_ZONE_ID="Z2FDTNDATAQYW2"  # CloudFront の固定ホストゾーンID
MANAGED_CACHING_OPTIMIZED="658327ea-f89d-4fab-a63d-7e88639e58f6"
MANAGED_SECURITY_HEADERS="67f7725c-6f97-4210-82d7-5512b31e9d03"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC_BLOG="$ROOT/blog"
SRC_ARTICLES="$ROOT/blog/2026"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

log() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
die() { printf '\033[1;31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

require_cli() {
  command -v aws >/dev/null || die "aws cli が見つかりません（source ~/.zshrc）"
  aws sts get-caller-identity >/dev/null 2>&1 || die "AWS 認証が未設定です（aws configure）"
}

# -------------------------------------------------------------
# 状態取得（冪等化用）
# -------------------------------------------------------------
get_zone_id() {
  aws route53 list-hosted-zones-by-name --dns-name "$DOMAIN" \
    --query "HostedZones[?Name=='${DOMAIN}.'].Id | [0]" --output text 2>/dev/null |
    sed 's|/hostedzone/||'
}

get_oac_id() {
  aws cloudfront list-origin-access-controls \
    --query "OriginAccessControlList.Items[?Name=='${BUCKET}-oac'].Id | [0]" \
    --output text 2>/dev/null | grep -v '^None$' || true
}

get_dist_id() {
  aws cloudfront list-distributions \
    --query "DistributionList.Items[?contains(Aliases.Items, '${DOMAIN}')].Id | [0]" \
    --output text 2>/dev/null | grep -v '^None$' || true
}

get_cert_arn() {
  aws acm list-certificates --region "$CF_REGION" \
    --query "CertificateSummaryList[?DomainName=='${DOMAIN}'].CertificateArn | [0]" \
    --output text 2>/dev/null | grep -v '^None$' || true
}

# -------------------------------------------------------------
# infra: S3 / OAC / ACM / CloudFront / Route53
# -------------------------------------------------------------
cmd_infra() {
  require_cli
  local account_id; account_id=$(aws sts get-caller-identity --query Account --output text)
  log "account=$account_id  domain=$DOMAIN  bucket=$BUCKET"

  # --- S3 バケット（非公開） ---
  if aws s3api head-bucket --bucket "$BUCKET" 2>/dev/null; then
    log "S3: 既存バケットを使用 ($BUCKET)"
  else
    log "S3: バケット作成 ($BUCKET / $REGION)"
    aws s3api create-bucket --bucket "$BUCKET" --region "$REGION" \
      --create-bucket-configuration LocationConstraint="$REGION" >/dev/null
  fi
  aws s3api put-public-access-block --bucket "$BUCKET" --public-access-block-configuration \
    'BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true'
  aws s3api put-bucket-versioning --bucket "$BUCKET" \
    --versioning-configuration Status=Enabled 2>/dev/null || true
  log "S3: パブリックアクセス全ブロック / バージョニング有効（上書き前の版に戻せる）"

  # --- OAC ---
  local oac_id; oac_id=$(get_oac_id)
  if [ -z "$oac_id" ]; then
    log "CloudFront: OAC 作成"
    oac_id=$(aws cloudfront create-origin-access-control --origin-access-control-config \
      "Name=${BUCKET}-oac,Description=OAC for ${BUCKET},SigningProtocol=sigv4,SigningBehavior=always,OriginAccessControlOriginType=s3" \
      --query 'OriginAccessControl.Id' --output text)
  else
    log "CloudFront: 既存 OAC を使用 ($oac_id)"
  fi

  # --- ACM（CloudFront 用は us-east-1 固定） ---
  local cert_arn; cert_arn=$(get_cert_arn)
  if [ -z "$cert_arn" ]; then
    log "ACM: 証明書リクエスト (${DOMAIN} / ${WWW_DOMAIN} / us-east-1)"
    cert_arn=$(aws acm request-certificate --region "$CF_REGION" \
      --domain-name "$DOMAIN" --subject-alternative-names "$WWW_DOMAIN" \
      --validation-method DNS --query CertificateArn --output text)

    log "ACM: DNS 検証レコードの取得待ち（最大90秒）"
    local rr="[]"
    for _ in $(seq 1 18); do
      rr=$(aws acm describe-certificate --region "$CF_REGION" --certificate-arn "$cert_arn" \
        --query 'Certificate.DomainValidationOptions[].ResourceRecord' --output json 2>/dev/null || echo '[]')
      [ "$rr" != "[]" ] && [ -n "$rr" ] && break
      sleep 5
    done
    [ "$rr" = "[]" ] && die "DNS 検証レコードが取得できませんでした"

    local zone_id; zone_id=$(get_zone_id)
    [ -z "$zone_id" ] && die "Route53 に ${DOMAIN} のホストゾーンがありません"
    python3 - "$rr" "$TMP/validation.json" <<'PY'
import json,sys
recs=json.loads(sys.argv[1]); out=sys.argv[2]
changes=[{"Action":"UPSERT","ResourceRecordSet":{
    "Name":r["Name"],"Type":r["Type"],"TTL":300,
    "ResourceRecords":[{"Value":r["Value"]}]}} for r in recs if r]
json.dump({"Comment":"acm-dns-validation","Changes":changes},open(out,"w"),indent=2)
PY
    aws route53 change-resource-record-sets --hosted-zone-id "$zone_id" \
      --change-batch "file://$TMP/validation.json" >/dev/null
    log "ACM: 検証中（最大10分）"
    aws acm wait certificate-validated --region "$CF_REGION" --certificate-arn "$cert_arn" \
      || die "証明書の検証が完了しませんでした（DNS 反映待ち・後で再実行してください）"
    log "ACM: 発行完了"
  else
    log "ACM: 既存証明書を使用 ($cert_arn)"
  fi

  # --- CloudFront ディストリビューション ---
  local dist_id; dist_id=$(get_dist_id)
  if [ -z "$dist_id" ]; then
    log "CloudFront: ディストリビューション作成"
    cat > "$TMP/dist.json" <<JSON
{
  "CallerReference": "aki-select-$(date +%Y%m%d%H%M%S)",
  "Aliases": {"Quantity": 2, "Items": ["${DOMAIN}", "${WWW_DOMAIN}"]},
  "DefaultRootObject": "index.html",
  "Origins": {"Quantity": 1, "Items": [{
    "Id": "s3-${BUCKET}",
    "DomainName": "${BUCKET}.s3.${REGION}.amazonaws.com",
    "OriginPath": "",
    "OriginAccessControlId": "${oac_id}",
    "S3OriginConfig": {"OriginAccessIdentity": ""}
  }]},
  "DefaultCacheBehavior": {
    "TargetOriginId": "s3-${BUCKET}",
    "ViewerProtocolPolicy": "redirect-to-https",
    "AllowedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"],
      "CachedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"]}},
    "Compress": true,
    "CachePolicyId": "${MANAGED_CACHING_OPTIMIZED}",
    "ResponseHeadersPolicyId": "${MANAGED_SECURITY_HEADERS}",
    "TrustedSigners": {"Enabled": false, "Quantity": 0},
    "TrustedKeyGroups": {"Enabled": false, "Quantity": 0},
    "SmoothStreaming": false,
    "FieldLevelEncryptionId": ""
  },
  "CustomErrorResponses": {"Quantity": 2, "Items": [
    {"ErrorCode": 403, "ResponsePagePath": "/404.html", "ResponseCode": "404", "ErrorCachingMinTTL": 10},
    {"ErrorCode": 404, "ResponsePagePath": "/404.html", "ResponseCode": "404", "ErrorCachingMinTTL": 10}
  ]},
  "Comment": "${DOMAIN} blog (S3 + CloudFront)",
  "Enabled": true,
  "HttpVersion": "http2and3",
  "IsIPV6Enabled": true,
  "PriceClass": "${PRICE_CLASS}",
  "Restrictions": {"GeoRestriction": {"RestrictionType": "none", "Quantity": 0}},
  "ViewerCertificate": {
    "ACMCertificateArn": "${cert_arn}",
    "SSLSupportMethod": "sni-only",
    "MinimumProtocolVersion": "TLSv1.2_2021",
    "Certificate": "${cert_arn}",
    "CertificateSource": "acm"
  },
  "WebACLId": ""
}
JSON
    dist_id=$(aws cloudfront create-distribution --distribution-config "file://$TMP/dist.json" \
      --query 'Distribution.Id' --output text)
    log "CloudFront: 作成完了 ($dist_id) / 反映待ち（10〜20分）"
    aws cloudfront wait distribution-deployed --id "$dist_id"
  else
    log "CloudFront: 既存ディストリビューションを使用 ($dist_id)"
  fi

  local dist_domain
  dist_domain=$(aws cloudfront get-distribution --id "$dist_id" --query 'Distribution.DomainName' --output text)

  # --- バケットポリシー（このディストリビューション経由のみ読み取り可） ---
  log "S3: バケットポリシー設定（OAC 経由のみ GetObject 許可）"
  aws s3api put-bucket-policy --bucket "$BUCKET" --policy "{
    \"Version\": \"2012-10-17\",
    \"Statement\": [{
      \"Sid\": \"AllowCloudFrontServicePrincipalReadOnly\",
      \"Effect\": \"Allow\",
      \"Principal\": {\"Service\": \"cloudfront.amazonaws.com\"},
      \"Action\": \"s3:GetObject\",
      \"Resource\": \"arn:aws:s3:::${BUCKET}/*\",
      \"Condition\": {\"StringEquals\": {\"AWS:SourceArn\": \"arn:aws:cloudfront::${account_id}:distribution/${dist_id}\"}}
    }]
  }"

  # --- Route53（A / AAAA を CloudFront へ ALIAS） ---
  local zone_id; zone_id=$(get_zone_id)
  [ -z "$zone_id" ] && die "Route53 に ${DOMAIN} のホストゾーンがありません"
  log "Route53: ${DOMAIN} / ${WWW_DOMAIN} の A・AAAA を CloudFront へ切り替え"
  cat > "$TMP/dns.json" <<JSON
{
  "Comment": "aki-select.jp -> CloudFront ${dist_id}",
  "Changes": [
    {"Action":"UPSERT","ResourceRecordSet":{"Name":"${DOMAIN}","Type":"A",
      "AliasTarget":{"HostedZoneId":"${CF_HOSTED_ZONE_ID}","DNSName":"${dist_domain}","EvaluateTargetHealth":false}}},
    {"Action":"UPSERT","ResourceRecordSet":{"Name":"${DOMAIN}","Type":"AAAA",
      "AliasTarget":{"HostedZoneId":"${CF_HOSTED_ZONE_ID}","DNSName":"${dist_domain}","EvaluateTargetHealth":false}}},
    {"Action":"UPSERT","ResourceRecordSet":{"Name":"${WWW_DOMAIN}","Type":"A",
      "AliasTarget":{"HostedZoneId":"${CF_HOSTED_ZONE_ID}","DNSName":"${dist_domain}","EvaluateTargetHealth":false}}},
    {"Action":"UPSERT","ResourceRecordSet":{"Name":"${WWW_DOMAIN}","Type":"AAAA",
      "AliasTarget":{"HostedZoneId":"${CF_HOSTED_ZONE_ID}","DNSName":"${dist_domain}","EvaluateTargetHealth":false}}}
  ]
}
JSON
  aws route53 change-resource-record-sets --hosted-zone-id "$zone_id" \
    --change-batch "file://$TMP/dns.json" >/dev/null
  log "完了: https://${DOMAIN}/  （DNS 反映に数分）"
}

# -------------------------------------------------------------
# 配信用ステージングを作成
#   aki-blog.html（記事一覧）を index.html として複製し、
#   aki-blog.html 自体は / へのリダイレクトに置き換える
# -------------------------------------------------------------
build_site() {
  local out="$TMP/site"
  rm -rf "$out"; mkdir -p "$out"
  cp "$SRC_ARTICLES"/*.html "$out/"
  cp "$SRC_ARTICLES/sitemap.xml" "$out/"
  cp "$SRC_BLOG/404.html" "$SRC_BLOG/robots.txt" "$out/"
  python3 - "$out" <<'PY'
import pathlib, re, sys
out = pathlib.Path(sys.argv[1])
top = (out / "aki-blog.html").read_text(encoding="utf-8")
canon = '<link rel="canonical" href="https://aki-select.jp/">'
if 'rel="canonical"' in top:
    top = re.sub(r'<link rel="canonical" href="[^"]*">', canon, top, count=1)
else:
    top = top.replace('</head>', canon + '\n</head>', 1)
(out / "index.html").write_text(top, encoding="utf-8")
(out / "aki-blog.html").write_text(
    '<!DOCTYPE html>\n<html lang="ja">\n<head>\n<meta charset="UTF-8">\n'
    '<meta name="robots" content="noindex">\n'
    '<link rel="canonical" href="https://aki-select.jp/">\n'
    '<meta http-equiv="refresh" content="0; url=/">\n'
    '</head>\n<body><p><a href="/">ブログトップへ</a></p></body>\n</html>\n',
    encoding="utf-8")
print("staging: index.html=", (out / "index.html").stat().st_size, "bytes")
PY
}

# -------------------------------------------------------------
# site: ファイル同期 + 無効化
# -------------------------------------------------------------
cmd_site() {
  require_cli
  local dist_id; dist_id=$(get_dist_id)
  [ -z "$dist_id" ] && die "ディストリビューションがありません（先に infra を実行）"

  build_site

  log "S3: 既存オブジェクトを削除（バージョニング有効なので復元可能）"
  aws s3 rm "s3://$BUCKET" --recursive --only-show-errors >/dev/null

  log "S3: サイトを / へ同期"
  aws s3 sync "$TMP/site" "s3://$BUCKET/" \
    --delete \
    --cache-control "public, max-age=0, must-revalidate" --only-show-errors

  log "CloudFront: キャッシュ無効化"
  aws cloudfront create-invalidation --distribution-id "$dist_id" --paths "/*" \
    --query 'Invalidation.Id' --output text

  log "完了: https://$DOMAIN/"
}

# -------------------------------------------------------------
# status
# -------------------------------------------------------------
cmd_status() {
  require_cli
  local dist_id; dist_id=$(get_dist_id)
  echo "distribution : ${dist_id:-<none>}"
  if [ -n "$dist_id" ]; then
    aws cloudfront get-distribution --id "$dist_id" \
      --query 'Distribution.{Domain:DomainName,Status:Status,Aliases:Aliases.Items}' --output json
  fi
  echo "cert         : $(get_cert_arn)"
  echo "zone         : $(get_zone_id)"
  echo "bucket       : $(aws s3 ls "s3://$BUCKET" --summarize 2>/dev/null | tail -2 | tr '\n' ' ')"
}

case "${1:-}" in
  infra)  cmd_infra ;;
  site)   cmd_site ;;
  status) cmd_status ;;
  *)      sed -n '2,22p' "${BASH_SOURCE[0]}"; exit 1 ;;
esac
