from fastapi import FastAPI

from app.api.routes import auth, products
from app.core.config import settings

app = FastAPI(title=settings.app_name)

app.include_router(auth.router, prefix="/api/v1")
app.include_router(products.router, prefix="/api/v1")


@app.get("/health", tags=["health"])
def health_check() -> dict[str, str]:
    return {"status": "ok"}
