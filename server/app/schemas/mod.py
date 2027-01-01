from pydantic import BaseModel, ConfigDict, Field

from app.models.mod import ModType


class ModOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: str | None
    file_name: str
    url: str
    file_hash: str
    size: int
    mod_type: ModType
    loader: str
    mc_version: str
    server_side: bool = True
    client_side: bool = True
    modrinth_project_id: str | None = None
    zip_mods_key: str | None = None


class ZipOverlay(BaseModel):
    required: list[ModOut]
    optional: list[ModOut]
    disabled: list[str]


class ExclusionCreate(BaseModel):
    key: str = Field(pattern=r"^[a-f0-9]{64}$")
    file_name: str = Field(min_length=5, max_length=255)
    client_side: bool
    server_side: bool


class ExclusionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    file_name: str
    client_side: bool
    server_side: bool


class ModUpdate(BaseModel):
    """Частичное обновление: меняются только переданные поля. Сам jar не меняется."""

    name: str | None = Field(None, max_length=128)
    description: str | None = Field(None, max_length=512)
    mod_type: ModType | None = None
    loader: str | None = Field(None, min_length=1, max_length=32)
    mc_version: str | None = Field(None, min_length=1, max_length=32)
    server_side: bool | None = None
    client_side: bool | None = None
