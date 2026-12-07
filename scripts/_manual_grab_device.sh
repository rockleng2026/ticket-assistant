#!/system/bin/sh
T=1796617800359
while : ; do
  N=$(date +%s%3N)
  [ $N -ge $T ] && break
  D=$((T-N))
  if [ $D -gt 40 ]; then sleep 0.02; fi
done
isorder() {
  F=$(timeout 1 dumpsys window 2>/dev/null | grep -m1 mCurrentFocus)
  case "$F" in *DmOrderActivity*|*ultron.view.activity*) return 0;; esac
  return 1
}
i=0
while [ $i -lt 60 ]; do
  echo "$(date +%s%3N) tap$i" >> /data/local/tmp/manual-grab.log
  F=$(dumpsys window 2>/dev/null | grep -m1 mCurrentFocus)
  case "$F" in
    *DmOrderActivity*|*ultron.view.activity*)
      break
      ;;
    *NcovSkuActivity*|*sku*|*SeatActivity*)
      input tap 798 2613
      ;;
    *)
      input tap 798 2613
      ;;
  esac
  i=$((i+1))
  sleep 0.050
done
if ! isorder; then
  echo "$(date +%s%3N) refresh" >> /data/local/tmp/manual-grab.log
  input swipe 632 2200 632 1100 260
  sleep 0.9
  echo "$(date +%s%3N) confirm-after-refresh" >> /data/local/tmp/manual-grab.log
  input tap 798 2613
  sleep 0.35
fi
  echo "$(date +%s%3N) submit-phase" >> /data/local/tmp/manual-grab.log
  j=0
  while [ $j -lt 3 ]; do
    echo "$(date +%s%3N) submit$j" >> /data/local/tmp/manual-grab.log
    input tap 798 2613
    j=$((j+1))
    sleep 0.22
  done
  F=$(timeout 1 dumpsys window 2>/dev/null | grep -m1 mCurrentFocus)
  case "$F" in
    *DmOrderActivity*|*ultron.view.activity*|*PayActivity*|*OrderDetail*)
      echo "$(date +%s%3N) submitted-stop" >> /data/local/tmp/manual-grab.log
      ;;
    *)
      echo "$(date +%s%3N) submit-retry" >> /data/local/tmp/manual-grab.log
      j=0
      while [ $j -lt 5 ]; do
        echo "$(date +%s%3N) submit$j" >> /data/local/tmp/manual-grab.log
        input tap 798 2613
        j=$((j+1))
        sleep 0.25
      done
      ;;
  esac
echo "$(date +%s%3N) t-end" >> /data/local/tmp/manual-grab.log
