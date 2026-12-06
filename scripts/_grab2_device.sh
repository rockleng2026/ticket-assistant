#!/system/bin/sh
T=1796537880396
while : ; do
  N=$(date +%s%3N)
  [ $N -ge $T ] && break
  D=$((T-N))
  if [ $D -gt 40 ]; then sleep 0.02; fi
done
act() {
  # ★ 必须加 timeout：dumpsys window 在有弹窗/多窗口时会**卡住**，
  #   脚本卡在 F=$(act) 就永远走不到提交段（2026-12-06 实测：进单了但没提交）。
  timeout 1 dumpsys window 2>/dev/null | grep -m1 mCurrentFocus
}
i=0
PICKED=0
while [ $i -lt 60 ]; do
  echo "$(date +%s%3N) tap$i $i" >> /data/local/tmp/grab2.log
  F=""
  if [ $((i % 3)) -eq 0 ]; then
    F=$(act)
  fi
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
        input tap 94 2093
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
# ★ 提交段**无条件连点**，不判断当前在哪一页：
#   在票价页 -> 点的是「确定」-> 进下单页 -> 后续点击自动落到「立即提交」
#   在下单页 -> 点的是「立即提交」
#   这样即使 dumpsys 卡死判断不出来，也一定能点到提交。
#   （2026-12-06 实测：进单了但卡在 activity 判断里，压根没提交。）
echo "$(date +%s%3N) submit-phase" >> /data/local/tmp/grab2.log
j=0
while [ $j -lt 8 ]; do
  echo "$(date +%s%3N) submit$j" >> /data/local/tmp/grab2.log
  input tap 798 2613
  j=$((j+1))
  sleep 0.30
done
echo "$(date +%s%3N) t-end" >> /data/local/tmp/grab2.log
