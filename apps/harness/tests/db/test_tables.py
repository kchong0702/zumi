from src.db import models  # noqa: F401
from src.db.base import Base
from src.db.mixins import AuditMixin


def test_every_table_is_audited():
    missing = [
        mapper.class_.__tablename__
        for mapper in Base.registry.mappers
        if not issubclass(mapper.class_, AuditMixin)
    ]

    assert missing == [], f"tables without AuditMixin: {missing}"
