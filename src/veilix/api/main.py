from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel


class Health(BaseModel):
    status: Literal["ok"] = "ok"


app = FastAPI(
    title="VEILIX",
    version="0.1.0",
    telemetry={"tracing": False, "metrics": False, "logs": False, "auto_configure": False},
)


@app.get("/v1/health")
def health() -> Health:
    return Health()
