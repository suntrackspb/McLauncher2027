from sqlalchemy import Boolean, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Pack(Base):
    """Фиксированная версия клиентского ZIP. Для Modrinth храним только метаданные."""

    __tablename__ = "packs"
    __table_args__ = (
        UniqueConstraint("key", "kind", "file_key", name="uq_pack_file"),
        UniqueConstraint("key", "kind", "sha512", name="uq_pack_content"),
        UniqueConstraint("key", "kind", "project_id", name="uq_pack_project"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(String(512))
    version: Mapped[str] = mapped_column(String(64))
    recommended: Mapped[bool] = mapped_column(Boolean)
    performance: Mapped[str] = mapped_column(String(8))
    file_name: Mapped[str] = mapped_column(String(255))
    file_key: Mapped[str] = mapped_column(String(512))
    size: Mapped[int] = mapped_column(Integer)
    sha512: Mapped[str] = mapped_column(String(128))
    url: Mapped[str] = mapped_column(String(2083))
    project_id: Mapped[str | None] = mapped_column(String(64))
    version_id: Mapped[str | None] = mapped_column(String(64))
