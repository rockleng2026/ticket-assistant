#!/system/bin/sh
T=1796032156304
while : ; do
  N=$(date +%s%3N)
  [ $N -ge $T ] && break
  D=$((T-N))
  if [ $D -gt 40 ]; then sleep 0.02; fi
done
echo "$(date +%s%3N) t0-buy" >> /data/local/tmp/manual-grab.log
input tap 798 2613
sleep 0.600
echo "$(date +%s%3N) t1-confirm" >> /data/local/tmp/manual-grab.log
input tap 798 2613
echo "$(date +%s%3N) t-end" >> /data/local/tmp/manual-grab.log
