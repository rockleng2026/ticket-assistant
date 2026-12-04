#!/system/bin/sh
T=1796353200006
while : ; do
  N=$(date +%s%3N)
  [ $N -ge $T ] && break
  D=$((T-N))
  if [ $D -gt 40 ]; then sleep 0.02; fi
done
isorder() {
  F=$(dumpsys window 2>/dev/null | grep -m1 mCurrentFocus)
  case "$F" in *OrderActivity*|*order*) return 0;; esac
  return 1
}
i=0
while [ $i -lt 50 ]; do
  echo "$(date +%s%3N) tap$i" >> /data/local/tmp/manual-grab.log
  input tap 798 2613
  i=$((i+1))
  if isorder; then
    break
  fi
  sleep 0.100
done
if ! isorder; then
  echo "$(date +%s%3N) refresh" >> /data/local/tmp/manual-grab.log
  input swipe 632 2200 632 1100 260
  sleep 0.9
  echo "$(date +%s%3N) confirm-after-refresh" >> /data/local/tmp/manual-grab.log
  input tap 798 2613
  sleep 0.35
fi
if isorder; then
  echo "$(date +%s%3N) reached-order" >> /data/local/tmp/manual-grab.log
  sleep 0.700
  echo "$(date +%s%3N) step-submit" >> /data/local/tmp/manual-grab.log
  input tap 798 2613
  j=0
  while [ $j -lt 8 ]; do
    echo "$(date +%s%3N) submit$j" >> /data/local/tmp/manual-grab.log
    input tap 798 2613
    j=$((j+1))
    sleep 0.15
  done
fi
echo "$(date +%s%3N) t-end" >> /data/local/tmp/manual-grab.log
