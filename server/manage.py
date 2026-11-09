"""Admin helper for the machine that runs the server.

  python manage.py enroll-code --label "CS Lab 1"    new one-time code for an agent
  python manage.py nodes                              list nodes
"""
import argparse

from sqlalchemy import select

from app import clock, cluster
from app.config import Settings
from app.db import Base, make_engine
from app.deps import Context
from app.models import Node
from sqlalchemy.orm import sessionmaker


def make_ctx() -> Context:
    settings = Settings()
    engine = make_engine(settings.db_url())
    from app import models  # noqa: F401
    Base.metadata.create_all(engine)
    return Context(settings, engine, sessionmaker(bind=engine, expire_on_commit=False))


def main() -> None:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("enroll-code")
    e.add_argument("--label", default="")
    e.add_argument("--hours", type=int, default=24)
    sub.add_parser("nodes")
    args = p.parse_args()
    ctx = make_ctx()
    with ctx.session() as db:
        if args.cmd == "enroll-code":
            code = cluster.enrollment_code(db, args.label, None, clock.now(), args.hours)
            db.commit()
            print(code.code)
        else:
            for n in db.scalars(select(Node)):
                print(f"{n.id:>3}  {n.name:<24} {n.status:<12} gpus={len(n.gpus)} rate={n.rate} runner={n.runner}")


if __name__ == "__main__":
    main()
