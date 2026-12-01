#!/system/bin/sh
T=1796110364845
while : ; do
  N=$(date +%s%3N)
  [ $N -ge $T ] && break
  D=$((T-N))
  if [ $D -gt 40 ]; then sleep 0.02; fi
done
i=0
ORD=0
while [ $i -lt 20 ]; do
  echo "$(date +%s%3N) tap$i" >> /data/local/tmp/manual-grab.log
  input tap 798 2613
  i=$((i+1))
  if [ $((i % 2)) -eq 0 ]; then
    F=$(dumpsys window 2>/dev/null | grep -m1 mCurrentFocus)
    case "$F" in
      *OrderActivity*|*order*)
        ORD=1
        echo "$(date +%s%3N) reached-order" >> /data/local/tmp/manual-grab.log
        ;;
    esac
  fi
  if [ $ORD -eq 1 ]; then
    if [ "0" -eq 0 ]; then break; fi
    if [ $i -ge 40 ]; then break; fi
  fi
  sleep 0.150
done
echo "$(date +%s%3N) t-end" >> /data/local/tmp/manual-grab.log
