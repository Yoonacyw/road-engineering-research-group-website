"""在本机交互式生成 Render 管理员密码哈希和会话密钥。"""

from __future__ import annotations

import getpass
import secrets

from admin_cloud import create_password_hash


def main() -> None:
    password = getpass.getpass("请输入管理员密码（至少 12 个字符）：")
    confirm = getpass.getpass("请再次输入管理员密码：")
    if password != confirm:
        raise SystemExit("两次输入的密码不一致。")
    try:
        password_hash = create_password_hash(password)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    print("\n请将以下两项分别填入 Render 环境变量：")
    print(f"ADMIN_PASSWORD_HASH={password_hash}")
    print(f"ADMIN_SESSION_SECRET={secrets.token_urlsafe(48)}")


if __name__ == "__main__":
    main()
