#!/usr/bin/env bash
# 從團隊單機部署的唯讀公開 API 抓一份快照。只讀我們自己的服務，不會打監理服務網。
# 用法：bash fetch.sh data/$(date +%Y%m%d)
# 請求之間間隔 5 秒；連續失敗兩次就停止。重跑同一個資料夾只會補缺的檔案。
set -u
out=${1:?請指定輸出資料夾}
base=${BASE_URL:-https://mvdis.chijiun.com}
mkdir -p "$out/st"
if [ ! -s "$out/meta.json" ]; then
  curl -sS -f -m 20 "$base/api/meta" -o "$out/meta.json" || exit 1
fi
fail=0
for n in $(python -I -c "import json,sys;print(' '.join(s['no'] for s in json.load(open(sys.argv[1],encoding='utf-8'))['stations']))" "$out/meta.json" | tr -d '\r'); do
  [ -s "$out/st/$n.json" ] && continue
  if curl -sS -f -m 20 "$base/api/station?dmvNo=$n" -o "$out/st/$n.tmp"; then
    mv "$out/st/$n.tmp" "$out/st/$n.json"; fail=0; echo "ok $n"
  else
    rm -f "$out/st/$n.tmp"; fail=$((fail + 1)); echo "fail $n"
    [ "$fail" -ge 2 ] && { echo '連續失敗兩次，停止'; exit 1; }
  fi
  sleep 5
done
echo "完成：$(ls "$out"/st/*.json | wc -l) 站"
