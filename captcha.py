"""Unified entry point for CNKI click-word and slider CAPTCHAs."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys

import requests
from cnki_captcha import CnkiCaptcha, CaptchaError


def main(argv=None):
    parser = argparse.ArgumentParser(description="知网滑块 / 点选验证码统一入口")
    parser.add_argument("--url", required=True, help="原文章链接或带查询参数的验证码链接")
    parser.add_argument("--type", choices=("auto", "slide", "click"), default="auto", help="默认按服务端实际题型自动处理")
    parser.add_argument("--update-link", action="store_true", help="验证后继续处理多轮验证及旧链接 newLink 更新")
    parser.add_argument("--attempts", type=int, default=1, help="每轮最多尝试次数，默认 1，不无限重试")
    parser.add_argument("--max-rounds", type=int, default=3, help="更新链接时最多验证轮数")
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--debug-dir", type=Path, help="可选：保存原始响应、预测和前景图；默认不在根目录生成图片")
    parser.add_argument("--json", action="store_true", help="输出 JSON 而不是仅输出返回链接")
    args = parser.parse_args(argv)
    try:
        with CnkiCaptcha(timeout=args.timeout, debug_dir=args.debug_dir) as client:
            if args.update_link:
                url = client.resolve(args.url, captcha_type=args.type, max_rounds=args.max_rounds, max_attempts=args.attempts)
                result = {"url": url, "last_verification": asdict(client.last_result) if client.last_result else None}
            else:
                verified = client.solve(args.url, captcha_type=args.type, max_attempts=args.attempts)
                url, result = verified.return_url, asdict(verified)
        print(json.dumps(result, ensure_ascii=False) if args.json else url)
        return 0
    except (CaptchaError, requests.RequestException, ValueError, RuntimeError, FileNotFoundError, KeyError) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
