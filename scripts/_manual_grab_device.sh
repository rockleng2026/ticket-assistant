#!/system/bin/sh
T=1796212800179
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
echo "$(date +%s%3N) step-buy" >> /data/local/tmp/manual-grab.log
input tap 798 2613
sleep 0.600
echo "$(date +%s%3N) step-confirm0" >> /data/local/tmp/manual-grab.log
input tap 798 2613
sleep 0.160
if ! isorder; then
  echo "$(date +%s%3N) step-tier0" >> /data/local/tmp/manual-grab.log
  input tap 74 1493
  sleep 0.160
  echo "$(date +%s%3N) step-confirm0" >> /data/local/tmp/manual-grab.log
  input tap 798 2613
  sleep 0.160
  if isorder; then break; fi
  echo "$(date +%s%3N) step-tier1" >> /data/local/tmp/manual-grab.log
  input tap 74 1693
  sleep 0.160
  echo "$(date +%s%3N) step-confirm1" >> /data/local/tmp/manual-grab.log
  input tap 798 2613
  sleep 0.160
  if isorder; then break; fi
  echo "$(date +%s%3N) step-tier2" >> /data/local/tmp/manual-grab.log
  input tap 74 1893
  sleep 0.160
  echo "$(date +%s%3N) step-confirm2" >> /data/local/tmp/manual-grab.log
  input tap 798 2613
  sleep 0.160
  if isorder; then break; fi
  echo "$(date +%s%3N) step-tier3" >> /data/local/tmp/manual-grab.log
  input tap 74 2093
  sleep 0.160
  echo "$(date +%s%3N) step-confirm3" >> /data/local/tmp/manual-grab.log
  input tap 798 2613
  sleep 0.160
  if isorder; then break; fi
  echo "$(date +%s%3N) step-tier4" >> /data/local/tmp/manual-grab.log
  input tap 74 2293
  sleep 0.160
  echo "$(date +%s%3N) step-confirm4" >> /data/local/tmp/manual-grab.log
  input tap 798 2613
  sleep 0.160
  if isorder; then break; fi
  echo "$(date +%s%3N) step-tier5" >> /data/local/tmp/manual-grab.log
  input tap 74 2493
  sleep 0.160
  echo "$(date +%s%3N) step-confirm5" >> /data/local/tmp/manual-grab.log
  input tap 798 2613
  sleep 0.160
  if isorder; then break; fi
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
