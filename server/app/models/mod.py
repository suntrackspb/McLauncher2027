import enum
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Enum, Index, Integer, String
from sqlalchemy import true as sa_true
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class ModType(str, enum.Enum):
    required = "required"
    optional = "optional"


class Mod(Base):
    __tablename__ = "mods"
    __table_args__ = (Index("uq_zip_mod_file", "zip_mods_key", "file_name", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)
    file_name: Mapped[str] = mapped_column(String(256))
    # NULL — прежний полный список по версии игры и загрузчику.
    zip_mods_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    url: Mapped[str] = mapped_column(String(512))
    file_hash: Mapped[str] = mapped_column(String(64))  # sha256
    size: Mapped[int] = mapped_column(Integer)
    mod_type: Mapped[ModType] = mapped_column(Enum(ModType))
    loader: Mapped[str] = mapped_column(String(32))  # forge / fabric / quilt / vanilla
    mc_version: Mapped[str] = mapped_column(String(32))
    # Заливать ли мод на сам сервер при синхронизации. Чисто клиентские моды
    # (миникарта, шейдеры) серверу не нужны, а некоторые его даже роняют.
    # Откуда мод поставлен из Modrinth — чтобы узнавать его в поиске.
    modrinth_project_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    client_side: Mapped[bool] = mapped_column(Boolean, default=True, server_default=sa_true())
    server_side: Mapped[bool] = mapped_column(Boolean, default=True, server_default=sa_true())
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class ZipExclusion(Base):
    """Явное отключение одного JAR из базовой сборки без перепаковки."""

    __tablename__ = "zip_exclusions"
    __table_args__ = (Index("uq_zip_exclusion_file", "zip_mods_key", "file_name", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    zip_mods_key: Mapped[str] = mapped_column(String(64))
    file_name: Mapped[str] = mapped_column(String(256))
    client_side: Mapped[bool] = mapped_column(Boolean)
    server_side: Mapped[bool] = mapped_column(Boolean)
