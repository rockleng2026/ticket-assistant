#!/system/bin/sh
T=1796617800350

# ---- 兼容层：老设备（toybox 0.7.x）没有 %3N、也没有 timeout ----
now_ms() {
  V=$(date +%s%3N 2>/dev/null)
  case "$V" in
    ''|*[!0-9]*) echo $(( $(date +%s) * 1000 )) ;;
    *) echo $V ;;
  esac
}
while : ; do
  N=$(now_ms)
  [ $N -ge $T ] && break
  D=$((T-N))
  if [ $D -gt 40 ]; then sleep 0.02; fi
done
act() {
  # ★ 必须加 timeout：dumpsys window 在有弹窗/多窗口时会**卡住**，
  #   脚本卡在 F=$(act) 就永远走不到提交段（2026-12-06 实测：进单了但没提交）。
  #   老设备（Mate 9 / Android 6~7 的 toybox）没有 timeout，用后台+kill 兜底。
  if command -v timeout >/dev/null 2>&1; then
    timeout 1 dumpsys window 2>/dev/null | grep -m1 mCurrentFocus
  else
    dumpsys window 2>/dev/null | grep -m1 mCurrentFocus &
    P=$!
    ( sleep 1; kill $P 2>/dev/null ) &
    wait $P 2>/dev/null
  fi
}
i=0
PICKED=0
# ★ 每次连点前先唤醒 + 解锁。
#   很多机型（尤其没插着充电的）会自动锁屏，锁屏时 input tap
#   落在锁屏界面上，等于白点。wm dismiss-keyguard + keyevent 82
#   在没有密码锁的机器上直接进桌面。
while [ $i -lt 60 ]; do
  if [ $((i % 4)) -eq 0 ]; then
    input keyevent KEYCODE_WAKEUP
    wm dismiss-keyguard 2>/dev/null
    input keyevent 82
  fi
  echo "$(now_ms) tap$i $i" >> /data/local/tmp/grab2.log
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
      if [ 0 -gt 0 ] && [ $PICKED -lt 3 ]; then
        echo "$(date +%s%3N) pick-tier$PICKED" >> /data/local/tmp/grab2.log
        input tap 0 0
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
# 先点 3 次（覆盖瞬时失败），间隔要短
j=0
while [ $j -lt 3 ]; do
  echo "$(date +%s%3N) submit$j" >> /data/local/tmp/grab2.log
  input tap 798 2613
  j=$((j+1))
  sleep 0.22
done
# ★ 收手检查：订单一旦生成，大麦会跳到支付页，
#   继续点就会落在支付页上（万一点到「取消订单」这单就没了）。
#   所以先看页面：已经离开下单页就收手；还在下单页说明提交失败，再补几刀。
F=$(timeout 1 dumpsys window 2>/dev/null | grep -m1 mCurrentFocus)
case "$F" in
  *DmOrderActivity*|*ultron.view.activity*|*PayActivity*|*OrderDetail*|*tradeorder*)
    echo "$(date +%s%3N) submitted-stop" >> /data/local/tmp/grab2.log
    ;;
  *)
    echo "$(date +%s%3N) submit-retry" >> /data/local/tmp/grab2.log
    j=0
    while [ $j -lt 5 ]; do
      echo "$(date +%s%3N) submit$j" >> /data/local/tmp/grab2.log
      input tap 798 2613
      j=$((j+1))
      sleep 0.25
    done
    ;;
esac
echo "$(date +%s%3N) t-end" >> /data/local/tmp/grab2.log
