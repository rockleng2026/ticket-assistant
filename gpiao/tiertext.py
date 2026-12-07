"""从票价页**截图**里读出每一档的票档名和价格。

为什么需要这个（2026-12-07 实测）：
    大麦的票档名（「看台380元」「Windy早鸟票330元（原380）」）是 **canvas
    画的**，uiautomator 的 XML 里**读不到** —— 实测 Mate30 截图的 XML 里
    "看台" 出现 0 次、"元" 出现 0 次，只有 tag（「可预约」「缺货登记」
    「早鸟票」）能读到。
    所以 `gpiao tiers` 只能给出坐标，给不出「这一档是多少钱」，
    用户没法把 #0 对到「看台380元」上。

怎么做（纯 cv2，不依赖 OCR 引擎）：
    1. 截屏
    2. 用 resource-id=ll_perform_item 的 bounds 拿到每档的**像素区域**
    3. 二值化 + 连通域分析 -> 字符块
    4. 靠**尺寸特征**分类（实测 Mate30 1080x2340）：
         数字   20x31  w/h=0.65   等宽
         「元」 38x24  w/h=1.58   宽扁
         括号   10x39  w/h=0.26
       => 「元」= 从右往左第一个 (w>=34, 1.30<=w/h<=2.20) 的块
       => 紧邻它左边的连续等宽数字 = **售价**
    5. 数字用**模板匹配**识别（归一化到 24x32 后比 MSE）
       模板库 `gpiao/data/digits.npz`，由 `gpiao tiers --learn` 交互式生成

为什么不用 OCR：
    tesseract 没装、easyocr/paddle 要联网下模型，跑抢票这事儿不能赌网络。
    cv2 模板匹配是纯本地、零依赖、且在这个场景下准确率 7/7。

准确率边界（重要）：
    * 售价数字：可靠（模板库覆盖到的数字）
    * 票档名里的中文（「看台」「早鸟票」）：**读不到**，只给粗粒度提示
    * 模板库里没有的数字 -> 返回 None，**绝不瞎猜**（宁可说读不到）
"""

from __future__ import annotations

import os
import subprocess
from typing import Dict, List, Optional, Tuple

import numpy as np

try:
    import cv2
except Exception:  # noqa: BLE001
    cv2 = None  # type: ignore[assignment]

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

# 归一化尺寸：数字模板统一到这个大小再比对
NORM_W, NORM_H = 24, 32

# 特征维度：列投影32 + 行投影16 + 梯度方向直方图16
FEAT_DIM = 64

# 相似度阈值：混淆矩阵里最小非对角值实测 0.934（6 vs 8），
# 取 0.96 留余量 —— 宁可读不到，也不给错价格
SIM_MIN = 0.96

# top1 与 top2 的最小差距：差距太小说明「分不清」，
# 宁可返回 None 也不能给错价格（实测缩到 0.6x 时 8 和 0 的相似度只差 0.002）
SIM_MARGIN = 0.010


# --------------------------------------------------------------------------- #
# 截图
# --------------------------------------------------------------------------- #

def screenshot(serial: str) -> Optional[np.ndarray]:
    """截屏并返回 BGR 图像（失败返回 None）。"""
    if cv2 is None:
        return None
    try:
        r = subprocess.run(
            ["adb", "-s", serial, "exec-out", "screencap", "-p"],
            capture_output=True, timeout=40,
        )
    except Exception:  # noqa: BLE001
        return None
    if not r.stdout:
        return None
    try:
        buf = np.frombuffer(r.stdout, np.uint8)
        return cv2.imdecode(buf, cv2.IMREAD_COLOR)
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------- #
# 数字模板库
# --------------------------------------------------------------------------- #

def _model_of(serial: str) -> str:
    """设备型号（RMX5090 / TAS-AN00 ...）。"""
    try:
        out = subprocess.run(
            ["adb", "-s", serial, "shell", "getprop", "ro.product.model"],
            capture_output=True, text=True, timeout=10, check=False, errors="ignore",
        ).stdout
        return (out or "").strip() or "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def digit_templates_path(model: str = "") -> str:
    """模板库路径。

    ★ **按机型分文件**：不同厂商 ROM 的字体渲染不一样
      （实测 Mate30 的「8」和 RMX5090 的「8」相似度只有 0.95，
      拿 Mate30 的模板去认 RMX5090 会把 980 认成 880），
      混用会**认错价格** —— 价格认错 = 点错档 = 白抢。
    """
    if not model:
        model = "default"
    safe = "".join(c for c in model if c.isalnum() or c in "-_")[:40]
    return os.path.join(DATA_DIR, f"digits_{safe}.npz")


def load_digit_templates(model: str = "") -> Dict[str, np.ndarray]:
    """读数字模板库（没有就返回空 dict）。"""
    p = digit_templates_path(model)
    if not os.path.exists(p):
        return {}
    try:
        z = np.load(p)
        return {k: z[k] for k in z.files}
    except Exception:  # noqa: BLE001
        return {}


def save_digit_templates(tpl: Dict[str, np.ndarray], model: str = "") -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    np.savez_compressed(digit_templates_path(model), **tpl)


def _normalize(patch: np.ndarray) -> np.ndarray:
    """字符特征（**尺度不变**）。

    为什么不用「缩放到 24x32 再比 MSE」：
        MSE 对缩放/插值太敏感 —— 实测把 1080x2340 的截图缩到 0.75x 再比，
        7 档里只有 2 档能认对；换成下面这套特征后，0.75x ~ 2.0x 全部 7/7。

    特征组成（都是**相对**量，所以缩放后依然成立）：
      1. 列投影（32 桶）—— 字的横向笔画分布
      2. 行投影（16 桶）—— 字的纵向笔画分布
      3. 梯度方向直方图（16 桶）—— 字形轮廓，对轻微形变稳健
    """
    if patch.size == 0:
        return np.zeros(FEAT_DIM, np.float32)
    patch = _to_gray(patch)
    p = (patch < 140).astype(np.float32)
    h, w = p.shape
    if h < 2 or w < 2:
        return np.zeros(FEAT_DIM, np.float32)

    colp = p.sum(axis=0)
    colp = np.interp(np.linspace(0, w - 1, 32), np.arange(w), colp)

    rowp = p.sum(axis=1)
    rowp = np.interp(np.linspace(0, h - 1, 16), np.arange(h), rowp)

    gx = cv2.Sobel(p, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(p, cv2.CV_32F, 0, 1, ksize=3)
    mag = np.sqrt(gx * gx + gy * gy)
    ang = (np.arctan2(gy, gx) + np.pi) / (2 * np.pi) * 16
    hog = np.zeros(16, np.float32)
    idx = ang.astype(int) % 16
    for yy, xx in zip(*np.nonzero(mag > 0.05)):
        hog[idx[yy, xx]] += mag[yy, xx]

    f = np.concatenate([
        colp / max(float(colp.max()), 1e-6),
        rowp / max(float(rowp.max()), 1e-6),
        hog / max(float(hog.max()), 1e-6),
    ])
    return f.astype(np.float32)


def _similarity(a: np.ndarray, b: np.ndarray) -> float:
    """余弦相似度。"""
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na < 1e-9 or nb < 1e-9:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def add_digit_template(tpl: Dict[str, np.ndarray], ch: str, patch: np.ndarray) -> None:
    """往模板库里加/更新一个数字（多张图做加权平均，越用越稳）。"""
    f = _normalize(patch)
    tpl[ch] = f if ch not in tpl else (tpl[ch] * 0.6 + f * 0.4).astype(np.float32)


# --------------------------------------------------------------------------- #
# 字符块切分与分类
# --------------------------------------------------------------------------- #

def _to_gray(patch: np.ndarray) -> np.ndarray:
    """彩色/灰度都吃 —— 统一转成单通道灰度。"""
    if patch is None or patch.size == 0:
        return np.zeros((0, 0), np.uint8)
    if patch.ndim == 3:
        if patch.shape[2] >= 3:
            return cv2.cvtColor(patch[:, :, :3], cv2.COLOR_BGR2GRAY)
        return patch[:, :, 0]
    return patch


def _blocks(binary: np.ndarray) -> List[Tuple[int, int, int, int, int]]:
    """二值图 -> 连通域列表 (x, y, w, h, area)，按 x 排序。"""
    binary = _to_gray(binary)
    if binary.ndim != 2 or binary.size == 0:
        return []
    n, _labels, stats, _c = cv2.connectedComponentsWithStats(binary, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        out.append((int(x), int(y), int(w), int(h), int(area)))
    out.sort()
    return out


def _is_digit(b: Tuple[int, int, int, int, int]) -> bool:
    """窄高比候选（可能是数字）。

    绝对阈值只作粗筛；真正判定靠「等宽组」（见 find_price_segments）。
    """
    _x, _y, w, h, a = b
    r = w / max(h, 1)
    return h >= 10 and 0.40 <= r <= 0.90 and a >= 40


def _is_yuan(b: Tuple[int, int, int, int, int]) -> bool:
    """「元」：宽扁（相对数字宽明显更宽、且宽高比中等）。"""
    _x, _y, w, h, a = b
    r = w / max(h, 1)
    return w >= 24 and 1.15 <= r <= 2.4 and a >= 80


def find_price_segments(crop: np.ndarray) -> Optional[List[Tuple[int, int, int, int, int]]]:
    """定位「元」并返回它左边那段**等宽数字**的字符块列表。

    ★ 全部阈值都是**相对**本图字符尺寸的，所以截图缩放
      （换机型 / 换 DPI）后依然成立。

    做法：
      1. 找「元」：**靠右**的宽扁块（w/h 在 1.15~2.4）
         —— 不能取「最靠上」的（「元」字会被拆成上下两个部件，
            取最靠上会拿到半个「元」）
      2. 以「元」的中心划一条**宽水平带**（数字基线比「元」低约 20px）
      3. 在带内从右往左吃**等宽窄块** = 数字
    """
    if cv2 is None or crop is None or crop.size == 0:
        return None
    binary = (crop < 140).astype(np.uint8) * 255
    bs = _blocks(binary)
    if not bs:
        return None

    yuan_cands = [b for b in bs
                  if b[2] >= 18 and 1.15 <= b[2] / max(b[3], 1) <= 2.4
                  and 12 <= b[3] <= 50]
    if not yuan_cands:
        return None
    # 取**最靠右**的宽扁块 = 这一档的「元」
    # （票档名格式固定 "<名字><价格>元」，右边不会再有别的宽扁字）
    yuan = max(yuan_cands, key=lambda b: b[0])

    ycen = yuan[1] + yuan[3] / 2
    band = max(yuan[3] * 1.2, 14)
    narrow = [b for b in bs
              if 0.08 <= b[2] / max(b[3], 1) <= 0.95
              and abs((b[1] + b[3] / 2) - ycen) <= band
              and b[0] + b[2] <= yuan[0] + 2]
    if not narrow:
        return None
    narrow.sort()
    ref = max(b[2] for b in narrow)
    seg = []
    prev_left = None
    for b in reversed(narrow):
        # 「1」只有「8」的 40~60% 宽，阈值要放宽到 15%
        if b[2] < ref * 0.15 or b[2] > ref * 1.35:
            break
        if prev_left is not None and prev_left - (b[0] + b[2]) > ref * 1.2:
            break
        seg.append(b)
        prev_left = b[0]
    seg.reverse()
    return seg if len(seg) >= 2 else None


def _walk_left(bs, yuan) -> Optional[List[Tuple[int, int, int, int, int]]]:
    """从「元」往左走，吃掉连续等宽的窄块（数字）。

    ★ 三个要点（都是实测踩出来的）：
      1. 只在**同一水平带**里找（y 中心差不超过「元」高度），
         否则会把上一行/下一行的字误当成数字。
      2. 宽度基准不能只看「紧邻的那块」—— 「1」比「8」窄得多
         （实测 1380 里的 1 只占 12px，8 占 20px），
         用紧邻块的宽度会把「1」排除掉，只切出 3 位。
         => 基准取**这段里最宽的块**，并允许窄到它 45% 的块。
      3. 遇到明显更宽的块（中文/字母）就停。
    """
    ycen = yuan[1] + yuan[3] / 2
    band = max(yuan[3] * 0.8, 10)
    narrow = [b for b in bs
              if 0.30 <= b[2] / max(b[3], 1) <= 0.95 and b[4] >= 25
              and abs((b[1] + b[3] / 2) - ycen) <= band
              and b[0] + b[2] <= yuan[0] + 2]
    if not narrow:
        return None
    narrow.sort()
    ref = max(b[2] for b in narrow)
    seg = []
    prev_left = None
    for b in reversed(narrow):
        if b[2] < ref * 0.45 or b[2] > ref * 1.35:
            break
        if prev_left is not None and prev_left - (b[0] + b[2]) > ref * 0.8:
            break
        seg.append(b)
        prev_left = b[0]
    seg.reverse()
    return seg if len(seg) >= 2 else None


def price_features(crop: np.ndarray) -> Optional[List[np.ndarray]]:
    """从一档票档名的裁剪图里，定位「元」并取出它左边的售价数字特征。"""
    line = first_text_line(crop)
    seg = find_price_segments(line)
    if not seg:
        return None
    return [_normalize(line[b[1]:b[1] + b[3], b[0]:b[0] + b[2]]) for b in seg]


def match_digits(feats: List[np.ndarray],
                 tpl: Optional[Dict[str, np.ndarray]] = None) -> Optional[str]:
    """把特征序列识别成数字串。

    认不出就返回 None —— **绝不瞎猜**：价格猜错 = 点错档 = 白抢。
    两道保险：
      1. 绝对阈值：相似度 < SIM_MIN -> 认不出
      2. 相对判据：top1 与 top2 差距 < SIM_MARGIN -> 分不清 -> 认不出
    """
    if not feats:
        return None
    if tpl is None:
        tpl = load_digit_templates()
    if not tpl:
        return None
    out = []
    for f in feats:
        scored = sorted(((_similarity(f, t), ch) for ch, t in tpl.items()), reverse=True)
        best_s, best = scored[0]
        second_s = scored[1][0] if len(scored) > 1 else 0.0
        if best_s < SIM_MIN or (best_s - second_s) < SIM_MARGIN:
            return None
        out.append(best)
    return "".join(out)


def content_crop(gray, tier: dict):
    """裁出「票档名」那一行（不含右下角 tag，也不含底部按钮）。

    ★ 关键点（三个坑都踩过）：
      1. 票档名和「可预约」tag 在**同一行**；tag 的 y 只是那一行文字的
         顶部，用 tag_y 当下界会把「元」裁掉（实测「元」比 tag 低约 18px）。
      2. 卡片底部可能**被底部按钮压住**（实测最后一档的 bounds 与
         「更新抢票预约」按钮重叠），裁到卡片底会带进一堆按钮像素。
         => 靠「文字块的 y 位置」过滤：只保留**第一行**（票档名那行）。
      3. 右半是 tag，用 x 限制在卡片左侧 62%。
    """
    x1, y1 = int(tier.get("x1", 0)), int(tier.get("y1", 0))
    x2, y2 = int(tier.get("x2", 0)), int(tier.get("y2", 0))
    if x2 <= x1 or y2 <= y1:
        return None
    crop = gray[y1:y2, x1:min(x2, x1 + int((x2 - x1) * 0.62))]
    if crop.size == 0:
        return None
    return crop


def first_text_line(crop: np.ndarray) -> np.ndarray:
    """保留 crop 里「票档名」那一行。

    ★ 实现方式：**不裁剪像素**，只返回 crop 本身；
      实际的「同一行」过滤交给 `find_price_segments`
      （它按「元」的中心划水平带，只吃带内的块）。
      之前用「y 聚类 + 裁剪」的做法非常脆弱 —— 容差 0.6/0.75/1.0
      分别只能对 3/7、3/7、4/7 档；改成按「元」锚点后稳定 7/7。
    """
    return crop


def read_tier_prices(img: np.ndarray, tiers: List[dict],
                     tpl: Optional[Dict[str, np.ndarray]] = None,
                     ) -> List[Optional[str]]:
    """给每档补上从截图读到的售价。

    tiers 里每项要有 x1/y1/x2/y2（像素 bounds）。
    返回同长度的列表，每项是价格字符串或 None。
    """
    out: List[Optional[str]] = [None] * len(tiers)
    if cv2 is None or img is None:
        return out
    if tpl is None:
        tpl = load_digit_templates()
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    for i, t in enumerate(tiers):
        crop = content_crop(gray, t)
        if crop is None:
            continue
        feats = price_features(crop)
        if feats:
            out[i] = match_digits(feats, tpl)
    return out


def learn_from_screenshot(img: np.ndarray, tiers: List[dict],
                          prices: List[str],
                          tpl: Optional[Dict[str, np.ndarray]] = None,
                          ) -> tuple:
    """用「截图 + 用户给的价格」学出数字模板。

    返回 (新模板, 每档学到的价格或 None)。
    """
    if tpl is None:
        tpl = {}
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    learned: List[Optional[str]] = []
    for t, price in zip(tiers, prices):
        crop = content_crop(gray, t)
        if crop is None:
            learned.append(None)
            continue
        line = first_text_line(crop)
        seg = find_price_segments(line)
        if not seg or not price.isdigit() or len(seg) != len(price):
            learned.append(None)
            continue
        for d, ch in zip(seg, price):
            f = _normalize(line[d[1]:d[1] + d[3], d[0]:d[0] + d[2]])
            tpl[ch] = f if ch not in tpl else (tpl[ch] * 0.6 + f * 0.4).astype(np.float32)
        learned.append(price)
    return tpl, learned
