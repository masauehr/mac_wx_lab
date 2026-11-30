#!/bin/bash
# 実行中の WRF 計算（wrf.exe）を一時停止・再開する。
# 使い方: bash physics/wrf_pause.sh stop | cont | status
# 停止中もメモリは使われたまま。計算結果には影響しない（止めた位置から続きを計算する）。
# 対象は「予報計算」の段階（wrf.exe）。WPS・real.exe の段階では使えない。
case "$1" in
  stop)   pkill -STOP -x wrf.exe && echo "一時停止しました（再開: bash physics/wrf_pause.sh cont）" ;;
  cont)   pkill -CONT -x wrf.exe && echo "再開しました" ;;
  status)
    # STAT が T なら停止中、R/S なら実行中
    ps -axo pid,stat,etime,pcpu,rss,comm | grep -E "wrf\.exe" | grep -v grep || echo "wrf.exe は動いていません"
    ;;
  *) echo "使い方: bash $0 stop|cont|status"; exit 1 ;;
esac
