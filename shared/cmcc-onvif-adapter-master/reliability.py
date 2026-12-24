"""可靠性小工具：重试退避、保活返回分类、区域错误识别。

独立成模块是为了能离线单测（bridge.py 导入即启动服务，不适合直接 import 测试）。
"""

# 区域错误：设备不在当前区域 / base_url 失效。命中后必须重新登录刷新
# 设备列表与 base_url，拿旧缓存反复重试永远好不了。
REGION_ERRORS = ("5100006",)


def is_region_error(resp_text):
    if not resp_text:
        return False
    text = str(resp_text)
    return any(e in text for e in REGION_ERRORS)


def backoff_delay(attempt, base=3.0, cap=60.0):
    """指数退避：第 1 次 base 秒，之后翻倍，封顶 cap 秒。attempt 从 1 开始。"""
    attempt = max(1, int(attempt))
    return min(cap, base * (2 ** (attempt - 1)))


# 保活接口成功时可能出现的返回码（不同区域/版本字段名不一，逐个兼容）
_SUCCESS_CODES = (0, "0", 200, "200", "OK", "ok", True)
_CODE_KEYS = ("code", "resultCode", "retCode", "errorCode", "status", "result")


def classify_keepalive(resp):
    """把 keepOpenLiveAddress 的返回分类成 (是否成功, 返回码, 说明)。

    规则：
    - 返回不是 dict（异常文本/空）=> 失败，码记为 resp 本身的截断文本。
    - dict 里能找到返回码字段：码在成功集合里才算成功，其余一律失败
      （旧版不管返回码是什么都打印「保活 OK」，流地址过期了也不知道）。
    - dict 里完全没有返回码字段：有 data 视为成功，否则失败。
    """
    if not isinstance(resp, dict):
        return False, "NO_RESP", str(resp)[:120]
    code = None
    found = False
    for key in _CODE_KEYS:
        if key in resp and resp[key] is not None:
            code = resp[key]
            found = True
            break
    msg = ""
    for key in ("msg", "message", "errorMsg", "desc"):
        if resp.get(key):
            msg = str(resp[key])[:120]
            break
    if not found:
        if resp.get("data"):
            return True, "OK", msg
        return False, "NO_CODE", msg or str(resp)[:120]
    return code in _SUCCESS_CODES, code, msg
