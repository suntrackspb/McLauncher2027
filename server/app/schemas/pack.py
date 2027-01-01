from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Key = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Kind = Literal["shader", "resourcepack"]
Performance = Literal["", "low", "medium", "high"]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=512)]
Version = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
ModrinthId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]


class PackOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: Kind
    name: str
    description: str
    version: str
    recommended: bool
    performance: Performance
    file_name: str
    size: int
    sha512: str
    url: str
    project_id: str | None
    version_id: str | None


class Catalog(BaseModel):
    key: Key
    items: list[PackOut]


class PackUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name | None = None
    description: Description | None = None
    recommended: bool | None = None
    performance: Performance | None = None


class ModrinthPack(PackUpdate):
    key: Key
    kind: Kind
    project_id: ModrinthId
    version_id: ModrinthId
    recommended: bool = False
    performance: Performance = ""
