#!/system/bin/sh
T=1796534280385
while : ; do
  N=$(date +%s%3N)
  [ $N -ge $T ] && break
  D=$((T-N))
  if [ $D -gt 40 ]; then sleep 0.02; fi
done
act() {
  dumpsys window 2>/dev/null | grep -m1 mCurrentFocus
}
i=0
PICKED=0
while [ $i -lt 60 ]; do
  echo "$(date +%s%3N) tap$i $i" >> /data/local/tmp/grab2.log
  F=$(act)
  case "$F" in
    *DmOrderActivity*|*ultron.view.activity*)
      break
      ;;
    *NcovSkuActivity*|*sku*|*SeatActivity*)
      # 进票价页后，**连点几次**目标档位：
      #   刚进页面时票档卡片可能还没渲染完，点一次会点空；
      #   连续多点几次就能覆盖「渲染完成的那一刻」。
      if [ 94 -gt 0 ] && [ $PICKED -lt 3 ]; then
        echo "$(date +%s%3N) pick-tier$PICKED" >> /data/local/tmp/grab2.log
        input tap 94 2293
        PICKED=$((PICKED+1))
        sleep 0.30
      fi
      input tap 798 2613
      ;;
    *)
      input tap 798 2613
      ;;
  esac
  i=$((i+1))
  sleep 0.050
done
if act | grep -q 'DmOrderActivity\|ultron.view.activity'; then
  echo "$(date +%s%3N) reached-order" >> /data/local/tmp/grab2.log
  sleep 0.12
  echo "$(date +%s%3N) step-submit" >> /data/local/tmp/grab2.log
  input tap 798 2613
  j=0
  while [ $j -lt 3 ]; do
    echo "$(date +%s%3N) submit$j" >> /data/local/tmp/grab2.log
    input tap 798 2613
    j=$((j+1))
    sleep 0.35
  done
fi
echo "$(date +%s%3N) t-end" >> {LOG}
