"""Local operator tools. Passwords are prompted, never passed on the command line."""

import argparse
import getpass
import json
from pathlib import Path

from sqlalchemy import create_engine, select, text

from xhs_platform.core.config import load_settings
from xhs_platform.monitoring.links import parse_link

from .auth import invite
from .schema import accounts
from .service import submit


def main():
    parser = argparse.ArgumentParser(description="受邀学员与首批监控导入")
    commands = parser.add_subparsers(dest="command", required=True)
    invitation = commands.add_parser("invite")
    invitation.add_argument("username")
    invitation.add_argument("--role", choices=["student", "operator"], default="student")
    importer = commands.add_parser("import")
    importer.add_argument("input", type=Path, help="JSON array of product/shop links")
    importer.add_argument("--operator", required=True)
    importer.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.command == "import":
        links = json.loads(args.input.read_text())
        if not isinstance(links, list) or not 1 <= len(links) <= 200:
            parser.error("首批导入需1—200条真实链接")
        targets = [parse_link(link) for link in links]
        unique = {(t.kind, t.platform_id): t.canonical_url for t in targets}
        if args.dry_run:
            print(
                json.dumps(
                    {"input": len(links), "unique": len(unique), "remote_requests": 0},
                    ensure_ascii=False,
                )
            )
            return
    settings = load_settings()
    engine = create_engine(settings.database_url.get_secret_value())
    try:
        with engine.begin() as conn:
            if conn.scalar(text("select current_database()")) != settings.expected_database:
                parser.error("数据库身份不匹配")
        if args.command == "invite":
            password = getpass.getpass("设置邀请口令（至少10位）: ")
            with engine.begin() as conn:
                uid = invite(conn, args.username, password, args.role)
            print(
                json.dumps({"account_id": str(uid), "username": args.username, "role": args.role})
            )
        else:
            with engine.connect() as conn:
                operator = (
                    conn.execute(
                        select(accounts).where(
                            accounts.c.username == args.operator,
                            accounts.c.role == "operator",
                            accounts.c.enabled.is_(True),
                        )
                    )
                    .mappings()
                    .one()
                )
            for index, link in enumerate(unique.values()):
                with engine.begin() as conn:
                    result = submit(
                        conn,
                        operator,
                        link,
                        "initial-import:"
                        + parse_link(link).kind
                        + ":"
                        + parse_link(link).platform_id,
                    )
                print(
                    json.dumps(
                        {"index": index + 1, "receipt": result["id"], "status": result["status"]},
                        ensure_ascii=False,
                    )
                )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
