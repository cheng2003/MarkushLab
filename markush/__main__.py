import argparse
import getpass
import ipaddress
import os
import sys
from pathlib import Path

import uvicorn

from .app import BASE, COOKIE, create_app
from markush.infrastructure.backup import backup, restore
from .storage import Store

LOOPBACK = {"127.0.0.1", "::1"}


def private_host(host):
    """Keep the plaintext trial listener on loopback or a private LAN address."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return  # A host name is resolved by the network stack; keep the operator's choice.
    if not (address.is_loopback or address.is_private or address.is_unspecified):
        raise ValueError("内网 HTTP 试用只允许私有地址或本机环回地址。")


def serve_settings(parser, args):
    """Validate serve arguments and report whether cookies and the WAL check are protected."""
    if bool(args.tls_cert) != bool(args.tls_key):
        parser.error("TLS 证书和密钥必须一起提供。")
    if args.local_preview and (args.host != "127.0.0.1" or args.tls_cert or args.behind_local_tls_proxy):
        parser.error("本机预览仅可在 127.0.0.1 启动。")
    if args.local_preview and args.allow_http_network:
        parser.error("本机预览与内网 HTTP 试用需分别启动。")
    if args.allow_http_network and (args.tls_cert or args.behind_local_tls_proxy):
        parser.error("已配置 TLS 时不需要 --allow-http-network。")
    protected = bool(args.tls_cert or args.behind_local_tls_proxy)
    if args.host not in LOOPBACK and not protected:
        if not args.allow_http_network:
            parser.error("内网监听请配置公司证书，或经本机 TLS 反向代理访问；仅内网试用可加 --allow-http-network。")
        private_host(args.host)
    return protected


def mailbox_settings(parser, args):
    """Build the email-only login configuration, or None when password login is used."""
    if not args.mailbox_login:
        return None
    if args.local_preview:
        parser.error("本机预览与邮箱登录需分别启动。")
    domains = tuple(sorted({part.strip().lower()
                            for value in (args.mailbox_domain or ["simcere.com"])
                            for part in value.split(",") if part.strip()}))
    admins = frozenset(value.strip().lower() for value in args.admin_email if value.strip())
    if not admins:
        parser.error("邮箱登录需要至少一个 --admin-email。")
    if any(email.rpartition("@")[2] not in domains for email in admins):
        parser.error("管理员邮箱的域名必须包含在 --mailbox-domain 中。")
    return {"domains": domains, "admins": admins}


def main():
    parser = argparse.ArgumentParser(prog="MarkushLab")
    parser.add_argument("--data", type=Path, default=Path(os.environ.get("MARKUSH_DATA", BASE / "instance")))
    commands = parser.add_subparsers(dest="command", required=True)
    user = commands.add_parser("add-user")
    user.add_argument("username")
    user.add_argument("--admin", action="store_true")
    serve = commands.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--frontend-build", choices=("dist", "dist-integration", "dist-chemistry", "dist-writing", "dist-delivery"), default="dist",
                       help="选择本工作树内已构建的前端目录")
    serve.add_argument("--tls-cert", type=Path)
    serve.add_argument("--tls-key", type=Path)
    serve.add_argument("--behind-local-tls-proxy", action="store_true")
    serve.add_argument("--local-preview", action="store_true", help="本机单人预览，直接进入工作台")
    serve.add_argument("--local-only", action="store_true", help="禁止本服务调用外部模型，包括自动任务")
    serve.add_argument("--allow-http-network", action="store_true",
                       help="内网试用：允许非环回地址以 HTTP 提供服务，流量不加密")
    serve.add_argument("--mailbox-login", action="store_true", help="使用公司邮箱登录，不需要密码")
    serve.add_argument("--mailbox-domain", action="append", default=[],
                       help="允许登录的邮箱域名，可重复；默认 simcere.com")
    serve.add_argument("--admin-email", action="append", default=[], help="管理员邮箱，可重复")
    save = commands.add_parser("backup")
    save.add_argument("archive", type=Path)
    load = commands.add_parser("restore")
    load.add_argument("archive", type=Path)
    load.add_argument("destination", type=Path)
    args = parser.parse_args()
    store = Store(args.data)
    try:
        if args.command == "add-user":
            if not store.database.exists():
                store.initialize()
            password = getpass.getpass("Password: ")
            if password != getpass.getpass("Confirm password: "):
                parser.error("密码两次输入不一致。")
            store.add_user(args.username, password, args.admin)
            print(f"Account created: {args.username}")
        elif args.command == "backup":
            print(backup(store, args.archive))
        elif args.command == "restore":
            print(restore(args.destination, args.archive))
        else:
            if args.local_only:
                os.environ["MARKUSH_LOCAL_ONLY"] = "1"
            protected = serve_settings(parser, args)
            mailbox = mailbox_settings(parser, args)
            static = BASE / "frontend" / args.frontend_build
            if not (static / "index.html").is_file():
                parser.error("请先构建前端。")
            if args.allow_http_network:
                print("警告：内网 HTTP 试用模式，流量不加密，仅限部门内网临时使用。", file=sys.stderr)
            if mailbox:
                print(f"邮箱登录已启用：域名 {', '.join(mailbox['domains'])}；"
                      f"管理员 {', '.join(sorted(mailbox['admins']))}", file=sys.stderr)
            os.environ.setdefault("MARKUSH_ENABLE_LAYERING", "admin")
            # Browser cookies share a hostname even when the TCP ports differ.
            cookie = {"dist-integration": "markush_integration_session",
                      "dist-chemistry": "markush_chemistry_session",
                      "dist-delivery": "markush_delivery_session",
                      "dist-writing": "markush_writing_session"}.get(args.frontend_build, COOKIE)
            api = create_app(args.data, static_dir=static, secure_cookie=protected, require_wal=protected,
                             local_preview=args.local_preview, mailbox=mailbox, session_cookie=cookie)
            uvicorn.run(api, host=args.host, port=args.port, workers=1, access_log=False,
                        proxy_headers=not args.local_preview,
                        ssl_certfile=str(args.tls_cert) if args.tls_cert else None,
                        ssl_keyfile=str(args.tls_key) if args.tls_key else None)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()

