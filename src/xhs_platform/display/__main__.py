"""Explicit release/bootstrap and pointer recovery using the same publisher."""
import argparse,json
from sqlalchemy import create_engine
from xhs_platform.core.config import load_settings
from xhs_platform.monitoring.readiness import verify_database
from .service import build,rollback

p=argparse.ArgumentParser();g=p.add_mutually_exclusive_group(required=True);g.add_argument('--build');g.add_argument('--rollback');a=p.parse_args()
s=load_settings();e=create_engine(s.database_url.get_secret_value());verify_database(e,s.expected_database)
try:print(json.dumps(build(e,a.build) if a.build else rollback(e,a.rollback)))
finally:e.dispose()
