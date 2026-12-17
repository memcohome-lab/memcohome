"""启动用户自己的存档服务器。"""

from __future__ import annotations

import argparse
import secrets
from pathlib import Path

from memory_symbiosis.privacy import ensure_private_dir, write_private_text
from memory_symbiosis.server import ArchiveServer


def main() -> None:
    parser = argparse.ArgumentParser(description="记忆共生自建服务器")
    parser.add_argument("--data", default="data", help="存档目录")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    data = Path(args.data)
    ensure_private_dir(data)
    token_path = data / "token.txt"
    if token_path.exists():
        token = token_path.read_text(encoding="utf-8").strip()
    else:
        token = secrets.token_urlsafe(24)
        write_private_text(token_path, token + "\n")
        print("已生成这台服务器的连接口令，并写在 data/token.txt。")
        print("请把口令填进记忆共生的安装向导。不要把口令发给别人。")
    server = ArchiveServer(data, token, args.host, args.port)
    server.start()
    print(f"记忆共生网页已打开：http://{args.host}:{server.port}/")
    print("放到公网时，请用 HTTPS 反向代理，不要把没有加密的地址直接暴露。")
    try:
        server._thread.join()
    except KeyboardInterrupt:
        server.stop()


if __name__ == "__main__":
    main()
