from uuid import UUID

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel
from sqlalchemy import and_, or_, select, text

from xhs_platform.contracts.core import CoreError
from xhs_platform.reports.datasets.package import serializable
from xhs_platform.reports.registry.schema import analysis_reports as table
from xhs_platform.reports.registry.service import read_report, retry_register


class Registration(BaseModel):
    run_id: UUID


def create_router(engine, root, expected_database):
    router = APIRouter(prefix='/api/v1/reports', tags=['reports'])

    def runtime_engine():
        return engine() if callable(engine) else engine

    def assert_database(conn):
        if conn.scalar(text('SELECT current_database()')) != expected_database:
            raise CoreError('DB_IDENTITY_MISMATCH', 'validation')

    @router.post('/register')
    def register(body: Registration):
        return serializable(retry_register(runtime_engine(), root, str(body.run_id), expected_database))

    @router.get('')
    def listing(limit: int = Query(50, ge=1, le=100), after: UUID | None = None):
        with runtime_engine().connect().execution_options(isolation_level='REPEATABLE READ') as conn, conn.begin():
            conn.execute(text('SET TRANSACTION READ ONLY'))
            assert_database(conn)
            query = select(table).order_by(table.c.generated_at.desc(), table.c.report_id.desc())
            if after:
                cursor = conn.execute(select(table).where(table.c.report_id == str(after))).mappings().first()
                if cursor is None:
                    raise CoreError('REPORT_CURSOR_INVALID', 'validation')
                query = query.where(or_(table.c.generated_at < cursor['generated_at'],
                    and_(table.c.generated_at == cursor['generated_at'], table.c.report_id < str(after))))
            rows = [dict(row) for row in conn.execute(query.limit(limit + 1)).mappings()]
            return {'items': serializable(rows[:limit]),
                    'next_cursor': rows[limit - 1]['report_id'] if len(rows) > limit else None}

    @router.get('/{report_id}')
    def detail(report_id: UUID):
        with runtime_engine().connect() as conn, conn.begin():
            conn.execute(text('SET TRANSACTION READ ONLY'))
            assert_database(conn)
            row, _ = read_report(conn, str(report_id), root)
            return serializable(row)

    @router.get('/{report_id}/content')
    def content(report_id: UUID):
        with runtime_engine().connect() as conn, conn.begin():
            conn.execute(text('SET TRANSACTION READ ONLY'))
            assert_database(conn)
            _, path = read_report(conn, str(report_id), root)
            return Response(path.read_bytes(), media_type='text/plain; charset=utf-8',
                            headers={'X-Content-Type-Options': 'nosniff'})
    return router
