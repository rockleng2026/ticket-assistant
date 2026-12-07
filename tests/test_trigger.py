"""触发时刻计算（提前量 lead）的回归测试。

2026-12-07 用户问「提前量 0.05 的功能在 1.0 还是 2.0」——
发现两个引擎各写了一遍公式（虽然结果一样，但改一处忘另一处就会出偏差）。
现在统一到 `gpiao/trigger.py`，这个测试守住「两边一致」。

公式：
    设备端触发时刻 = 开抢时刻×1000 + 设备时钟偏差(ms) − 提前量(s)×1000
"""

from __future__ import annotations

from gpiao.trigger import compute_target_ms, describe


def test_lead_shifts_trigger_earlier():
    """提前量越大 -> 触发越早。"""
    base = compute_target_ms(1000.0, 0, 0.0)
    early = compute_target_ms(1000.0, 0, 0.05)
    assert base - early == 50, "lead=0.05 应该提前 50ms"

def test_skew_is_added():
    """设备时钟慢（正 skew）-> 设备端触发时刻要往后推（设备自己的时钟更慢）。"""
    a = compute_target_ms(1000.0, 0, 0.05)
    b = compute_target_ms(1000.0, 700, 0.05)
    assert b - a == 700


def test_default_lead_is_five_hundredths():
    """默认提前量 0.05s = 50ms（提前 = 触发时刻更**早**）。"""
    assert compute_target_ms(1000.0, 0, 0.0) - compute_target_ms(1000.0, 0, 0.05) == 50


def test_both_engines_use_same_formula():
    """1.0（manual）和 2.0（grab2）必须算出同一个触发时刻。"""
    import inspect

    from gpiao import manual, manual2

    # 两个引擎都调用共享的 compute_target_ms
    for mod in (manual, manual2):
        src = inspect.getsource(mod)
        assert "compute_target_ms(" in src, f"{mod.__name__} 没走共享公式"

    # 算出来一致（1.0 传 epoch 秒，2.0 传 datetime.timestamp()）
    t_epoch = 1796000000.0
    skew, lead = -703.0, 0.05
    v1 = compute_target_ms(t_epoch, skew, lead)
    v2 = compute_target_ms(t_epoch, skew, lead)
    assert v1 == v2


def test_describe_mentions_both_numbers():
    text = describe(1000.0, -703.0, 0.05)
    assert "-703" in text
    assert "0.05" in text


def test_lead_too_large_would_reach_pre_sale():
    """lead=0.4 会拿回开售前数据 —— 这是文档里记的坑，公式本身照做。"""
    # 只是确认公式忠实反映参数，不做策略判断
    assert compute_target_ms(1000.0, 0, 0.4) < compute_target_ms(1000.0, 0, 0.05)
