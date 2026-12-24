#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
凭据加密工具（跨平台，纯 Python 标准库，无第三方依赖）。

用途：把和家亲账号密码加密成 cred.enc，运行时用「种子文件」解密到环境变量，
明文不落盘。种子文件必须放在项目目录之外，拷走项目（含 cred.enc）也解不开。

算法：PBKDF2-HMAC-SHA256 派生密钥 + HMAC-SHA256 流加密 + HMAC 认证（encrypt-then-MAC）。

命令：
  python cred_tool.py gen-seed <种子文件路径>
      生成 32 字节随机种子文件（只生成一次，务必备份，且不要放进项目目录）。

  python cred_tool.py set <种子文件> <cred.enc>
      交互式输入手机号和密码（密码不回显），加密写入 cred.enc。

  python cred_tool.py show <种子文件> <cred.enc>
      解密并查看（手机号脱敏、密码以长度显示），用于验证。

  python cred_tool.py env <种子文件> <cred.enc>
      输出 shell 可 eval 的 export 语句，供启动脚本注入环境变量。
"""
import sys
import os
import json
import hmac
import base64
import struct
import hashlib
import argparse
import getpass

ITERATIONS = 200000
KEY_LEN = 32


def _derive(seed, salt, iterations=ITERATIONS):
    return hashlib.pbkdf2_hmac("sha256", seed, salt, iterations, dklen=KEY_LEN)


def _keystream(key, nonce, length):
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(hmac.new(key, nonce + struct.pack(">Q", counter), hashlib.sha256).digest())
        counter += 1
    return bytes(out[:length])


def encrypt(plain, seed, iterations=ITERATIONS):
    salt = os.urandom(16)
    nonce = os.urandom(16)
    key = _derive(seed, salt, iterations)
    ks = _keystream(key, nonce, len(plain))
    ct = bytes(a ^ b for a, b in zip(plain, ks))
    tag = hmac.new(key, b"TAG" + nonce + ct, hashlib.sha256).digest()
    return {
        "v": 1,
        "iter": iterations,
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ct": base64.b64encode(ct).decode("ascii"),
        "tag": base64.b64encode(tag).decode("ascii"),
    }


def decrypt(obj, seed):
    if obj.get("v") != 1:
        raise ValueError("不支持的凭据格式版本")
    salt = base64.b64decode(obj["salt"])
    nonce = base64.b64decode(obj["nonce"])
    ct = base64.b64decode(obj["ct"])
    tag = base64.b64decode(obj["tag"])
    key = _derive(seed, salt, int(obj.get("iter", ITERATIONS)))
    expect = hmac.new(key, b"TAG" + nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expect):
        raise ValueError("凭据校验失败：种子文件不对，或 cred.enc 被篡改")
    ks = _keystream(key, nonce, len(ct))
    return bytes(a ^ b for a, b in zip(ct, ks))


def _read_seed(path):
    with open(path, "rb") as f:
        seed = f.read()
    if len(seed) < 16:
        raise ValueError("种子文件内容太短（应至少 16 字节）")
    return seed


def _shell_quote(s):
    # POSIX sh 单引号转义：' -> '\''
    return "'" + str(s).replace("'", "'\\''") + "'"


def cmd_gen_seed(args):
    path = args.seed
    if os.path.exists(path) and not args.force:
        print(f"种子文件已存在，未改动：{path}")
        print("如需重新生成，加 --force（注意：换了种子后旧的 cred.enc 就解不开了）。")
        return 1
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    with open(path, "wb") as f:
        f.write(os.urandom(32))
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass
    print(f"已生成种子文件：{path}")
    print("⚠ 请把它放在项目目录之外，并单独备份；不要提交/拷给别人。")
    print("⚠ 丢失种子 = 无法解密 cred.enc，只能重新设置账号密码。")
    return 0


def cmd_set(args):
    seed = _read_seed(args.seed)
    phone = input("和家亲手机号：").strip()
    password = getpass.getpass("和家亲密码（不回显）：")
    if not phone or not password:
        print("手机号或密码为空，已取消。")
        return 1
    plain = json.dumps({"phone": phone, "password": password}, ensure_ascii=False).encode("utf-8")
    obj = encrypt(plain, seed)
    parent = os.path.dirname(os.path.abspath(args.cred))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    with open(args.cred, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(args.cred, 0o600)
    except Exception:
        pass
    print(f"已加密写入：{args.cred}")
    print("明文账号密码没有落盘。运行时用种子文件解密。")
    return 0


def _load_creds(args):
    seed = _read_seed(args.seed)
    with open(args.cred, "r", encoding="utf-8") as f:
        obj = json.load(f)
    plain = decrypt(obj, seed)
    return json.loads(plain.decode("utf-8"))


def cmd_show(args):
    c = _load_creds(args)
    phone = c.get("phone", "")
    pw = c.get("password", "")
    shown = (phone[:3] + "****" + phone[-4:]) if len(phone) >= 7 else "****"
    print(f"手机号：{shown}")
    print(f"密码长度：{len(pw)}（不显示明文）")
    return 0


def cmd_env(args):
    c = _load_creds(args)
    print("export CMCC_PHONE=" + _shell_quote(c.get("phone", "")))
    print("export CMCC_PASSWORD=" + _shell_quote(c.get("password", "")))
    return 0


def main():
    p = argparse.ArgumentParser(description="和家亲凭据加密工具")
    sub = p.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("gen-seed", help="生成随机种子文件")
    g.add_argument("seed")
    g.add_argument("--force", action="store_true")
    g.set_defaults(func=cmd_gen_seed)

    s = sub.add_parser("set", help="输入账号密码并加密写入 cred.enc")
    s.add_argument("seed")
    s.add_argument("cred")
    s.set_defaults(func=cmd_set)

    sh = sub.add_parser("show", help="验证解密（脱敏显示）")
    sh.add_argument("seed")
    sh.add_argument("cred")
    sh.set_defaults(func=cmd_show)

    e = sub.add_parser("env", help="输出 export 语句供启动脚本 eval")
    e.add_argument("seed")
    e.add_argument("cred")
    e.set_defaults(func=cmd_env)

    args = p.parse_args()
    try:
        return args.func(args)
    except Exception as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
