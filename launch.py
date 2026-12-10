"""本机网页服务入口：始终只启动服务，不自动打开浏览器。"""
import argparse
import json
import os
import socket
import urllib.request
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description="BOSS 智能求职助手")
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--no-browser", action="store_true", help="兼容旧参数；服务始终不会自动打开浏览器")
    args = parser.parse_args()
    os.chdir(ROOT)
    with socket.socket() as connection:
        occupied = connection.connect_ex(("127.0.0.1", args.port)) == 0
    url = f"http://127.0.0.1:{args.port}"
    if occupied:
        try:
            with urllib.request.urlopen(url + "/api/health", timeout=2) as response:
                health = json.load(response)
            with urllib.request.urlopen(url, timeout=2) as response:
                is_dashboard = "BOSS直聘自动化控制台" in response.read().decode("utf-8")
            if health.get("status") == "ok" and is_dashboard:
                print(f"求职控制台已经运行：{url}")
                return 0
        except (OSError, ValueError):
            pass
        print(f"端口 {args.port} 已被占用；可用 --port 8011 指定其他端口。")
        return 1
    print(f"求职控制台服务：{url}（后台运行，不自动打开浏览器）")
    uvicorn.run("boss_app.main:app", host="127.0.0.1", port=args.port, reload=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
