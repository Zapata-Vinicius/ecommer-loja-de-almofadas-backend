from pydantic import BaseModel


class PrintUploadResponse(BaseModel):
    file_key: str
    content_type: str
    size_bytes: int
