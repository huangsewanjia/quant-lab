#!/usr/bin/env bash
# wk-verify-doc.sh — WeKnora 入库三件套回读闸门（tags / custom_metadata 必填字段 / summary）
#
# 用法：
#   wk-verify-doc.sh <document_id>
#   wk-verify-doc.sh --kb <kb_id|kb_name>
#   wk-verify-doc.sh --kb "研报正文·储能"
# 环境：
#   WEKNORA_BASE_URL  默认 http://127.0.0.1:8080/api/v1
#   WEKNORA_API_KEY   未设置时从 systemd-creds 解密
#   FAILED_VERIFY     失败清单，默认 ./failed_verify.jsonl
# 退出码：0 全过；1 有失败；2 参数/连接错误。
set -uo pipefail

BASE="${WEKNORA_BASE_URL:-http://127.0.0.1:8080/api/v1}"
CRED="${WEKNORA_CRED:-/home/moyongkai/.config/multica/secrets/WEKNORA_API_KEY.cred}"
KEY="${WEKNORA_API_KEY:-$(systemd-creds --user decrypt "$CRED" - 2>/dev/null)}"
FAILED="${FAILED_VERIFY:-failed_verify.jsonl}"
REQJSON='["report_id","source","source_url","org_name","org_type","publish_date","pages","fetched_at","citation_level","topic","report_meta_key"]'

if [[ -z "${KEY}" ]]; then
  echo "ERROR: no API key (set WEKNORA_API_KEY or decrypt $CRED)" >&2
  exit 2
fi

usage() {
  sed -n '3,12p' "$0" | sed 's/^# \{0,1\}//'
}

check_one() {
  local id="$1" body rc tags summary desc missing reasons=()
  body="$(curl -sS --max-time 30 -H "X-API-Key: ${KEY}" "${BASE}/knowledge/${id}")" || {
    echo "FAIL ${id} http_error"; echo "{\"id\":\"${id}\",\"reasons\":[\"http_error\"]}" >> "$FAILED"; return 1; }
  rc="$(jq -r '.success // false' <<<"$body")"
  if [[ "$rc" != "true" ]]; then
    echo "FAIL ${id} not_found"; echo "{\"id\":\"${id}\",\"reasons\":[\"not_found\"]}" >> "$FAILED"; return 1
  fi
  tags="$(jq -r '(.data.tags // []) | length' <<<"$body")"
  summary="$(jq -r '.data.summary_status // ""' <<<"$body")"
  desc="$(jq -r '(.data.description // "") | length' <<<"$body")"
  missing="$(jq -r --argjson req "$REQJSON" '(.data.custom_metadata // {}) as $md | [$req[] as $k | select(($md|has($k))|not) | $k] | join(",")' <<<"$body")"
  [[ "$tags" -lt 1 ]] && reasons+=("tags")
  [[ -n "$missing" ]] && reasons+=("missing:${missing}")
  [[ "$summary" != "completed" ]] && reasons+=("summary:${summary:-empty}")
  [[ "$desc" -lt 1 ]] && reasons+=("description")
  if [[ ${#reasons[@]} -eq 0 ]]; then
    echo "PASS ${id}"
    return 0
  fi
  local title
  title="$(jq -r '.data.title // ""' <<<"$body")"
  echo "FAIL ${id} ${reasons[*]} | ${title}"
  jq -nc --arg id "$id" --arg title "$title" --arg summary "$summary" \
        --arg reasons "${reasons[*]}" '{id:$id,title:$title,summary_status:$summary,reasons:($reasons|split(" "))}' >> "$FAILED"
  return 1
}

resolve_kb() {
  local arg="$1"
  if [[ "$arg" =~ ^[0-9a-fA-F-]{36}$ ]]; then echo "$arg"; return 0; fi
  local id
  id="$(curl -sS --max-time 30 -H "X-API-Key: ${KEY}" "${BASE}/knowledge-bases?page=1&page_size=200" \
        | jq -r --arg n "$arg" '.data[] | select(.name==$n) | .id' | head -1)"
  [[ -n "$id" ]] && echo "$id" || return 1
}

check_kb() {
  local kb_id="$1" page=1 total=0 pass=0 fail=0 body ids id
  while :; do
    body="$(curl -sS --max-time 60 -H "X-API-Key: ${KEY}" \
      "${BASE}/knowledge-bases/${kb_id}/knowledge?page=${page}&page_size=100")" || return 2
    ids="$(jq -r '.data[]?.id' <<<"$body")"
    [[ -z "$ids" ]] && break
    while IFS= read -r id; do
      total=$((total+1))
      if check_one "$id"; then pass=$((pass+1)); else fail=$((fail+1)); fi
    done <<<"$ids"
    local n; n="$(jq -r '(.data // []) | length' <<<"$body")"
    local tot; tot="$(jq -r '.total // 0' <<<"$body")"
    [[ "$n" -lt 100 || $((page*100)) -ge "$tot" ]] && break
    page=$((page+1)); sleep 0.5
  done
  echo "SUMMARY kb=${kb_id} total=${total} pass=${pass} fail=${fail}"
  [[ "$fail" -eq 0 ]]
}

main() {
  if [[ $# -lt 1 ]]; then usage; exit 2; fi
  case "$1" in
    --kb)
      [[ $# -lt 2 ]] && { usage; exit 2; }
      local kb_id; kb_id="$(resolve_kb "$2")" || { echo "ERROR: kb not found: $2" >&2; exit 2; }
      check_kb "$kb_id"; exit $? ;;
    -h|--help) usage; exit 0 ;;
    -*)
      usage; exit 2 ;;
    *)
      check_one "$1"; exit $? ;;
  esac
}

main "$@"
