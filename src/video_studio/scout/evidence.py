"""The evidence model shared by the scout sources and the niche ideas (UPS-692)."""

from pydantic import BaseModel, Field


class Evidence(BaseModel):
    id: str = Field(min_length=1)
    title: str = ""
    url: str = ""
    text: str = ""
