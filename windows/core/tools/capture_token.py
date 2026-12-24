# -*- coding: utf-8 -*-
"""
mitmproxy addon：抓取和家亲 App 的云端流量，专找 jwtoken 来源。
用法：mitmdump -p 8080 --ssl-insecure -s capture_token.py
抓到的流量保存到同目录 capture_log.jsonl，发给分析者即可。

重点捕获：
  - 所有 komect.com 域名的请求/响应
  - URL 或请求头或响应体里出现 jwtoken / token / getLiveAddress 的流量
  - WebSocket 消息（设备控制通道）
"""
import json, os, time, datetime

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "capture_log.jsonl")

# 关注的关键字
KEYWORDS = ("jwtoken", "jwt", "token", "getliveaddress", "getlive", "loginby", "querylist", "authorization")


def _is_interesting(flow):
    """判断这条流量是否值得记录。"""
    req = flow.request
    host = req.host.lower()
    if "komect" in host or "hijq" in host or "10086" in host:
        return True
    url = req.url.lower()
    if any(k in url for k in KEYWORDS):
        return True
    for k, v in req.headers.items():
        if any(w in k.lower() or w in str(v).lower() for w in ("jwtoken", "authorization", "token")):
            return True
    return False


def _safe_text(data, limit=8000):
    """二进制转安全文本。"""
    if data is None:
        return ""
    try:
        s = data.decode("utf-8", errors="replace")
    except Exception:
        s = str(data[:limit])
    return s[:limit]


def _record(flow, kind, extra=None):
    req = flow.request
    entry = {
        "time": datetime.datetime.now().isoformat(timespec="seconds"),
        "kind": kind,
        "method": req.method,
        "url": req.url,
        "host": req.host,
        "request_headers": dict(req.headers),
        "request_body": _safe_text(req.content),
    }
    if flow.response is not None:
        entry["status"] = flow.response.status_code
        entry["response_headers"] = dict(flow.response.headers)
        entry["response_body"] = _safe_text(flow.response.content)
    if extra:
        entry.update(extra)
    # 高亮：这是否是取流/鉴权关键请求
    blob = (req.url + str(dict(req.headers)) + entry.get("response_body", "")).lower()
    hits = [k for k in KEYWORDS if k in blob]
    entry["keyword_hits"] = hits
    if hits:
        entry["IMPORTANT"] = True
    try:
        with open(OUT, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"[capture] 写文件失败: {e}", flush=True)
    if entry.get("IMPORTANT"):
        print(f"[capture] ★重点 {req.method} {req.url[:100]}  命中={hits}", flush=True)


def request(flow):
    try:
        if _is_interesting(flow):
            # 请求阶段先记一条（此时无响应）
            _record(flow, "request")
    except Exception as e:
        print(f"[capture] request 异常: {e}", flush=True)


def response(flow):
    try:
        if _is_interesting(flow):
            # 响应阶段再记一条（含响应体）
            _record(flow, "response")
    except Exception as e:
        print(f"[capture] response 异常: {e}", flush=True)


def websocket_message(flow):
    try:
        msg = flow.websocket.messages[-1]
        direction = "->" if msg.from_client else "<-"
        entry = {
            "time": datetime.datetime.now().isoformat(timespec="seconds"),
            "kind": "websocket",
            "url": flow.request.url,
            "direction": direction,
            "content": _safe_text(msg.content, 4000),
        }
        with open(OUT, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        print(f"[capture] WS {direction} {flow.request.url[:70]}", flush=True)
    except Exception as e:
        print(f"[capture] websocket 异常: {e}", flush=True)


def done():
    print(f"\n[capture] 抓包结束，结果已保存到:\n  {OUT}", flush=True)
