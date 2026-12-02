#!/system/bin/sh
T=1796185335191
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
  echo "$(date +%s%3N) step-tier500" >> /data/local/tmp/manual-grab.log
  input tap 74 1430
  sleep 0.160
  echo "$(date +%s%3N) step-confirm500" >> /data/local/tmp/manual-grab.log
  input tap 798 2613
  sleep 0.160
  if isorder; then break; fi
  echo "$(date +%s%3N) step-tier580" >> /data/local/tmp/manual-grab.log
  input tap 74 1630
  sleep 0.160
  echo "$(date +%s%3N) step-confirm580" >> /data/local/tmp/manual-grab.log
  input tap 798 2613
  sleep 0.160
  if isorder; then break; fi
  echo "$(date +%s%3N) step-tier880" >> /data/local/tmp/manual-grab.log
  input tap 74 1830
  sleep 0.160
  echo "$(date +%s%3N) step-confirm880" >> /data/local/tmp/manual-grab.log
  input tap 798 2613
  sleep 0.160
  if isorder; then break; fi
fi
if isorder; then
  echo "$(date +%s%3N) reached-order" >> /data/local/tmp/manual-grab.log
fi
echo "$(date +%s%3N) t-end" >> /data/local/tmp/manual-grab.log
