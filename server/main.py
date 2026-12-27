import html
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .auth import DB
from .auth import api as auth
from .db import ORIGIN, ROOT, init, one, scalar
from .media import JOBS
from .media import api as media
from .security import Guard
from .social import api as social

WEB = ROOT / "web"


@asynccontextmanager
async def lifespan(app):
    init()
    yield


app = FastAPI(
    title="Unitok",
    version="1.1.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)
app.add_middleware(Guard)
app.include_router(auth)
app.include_router(media)
app.include_router(social)


@app.exception_handler(RequestValidationError)
async def bad_request(req, exc):
    return JSONResponse({"detail": "Проверьте параметры запроса"}, status_code=422)


@app.get("/health")
def health(db=DB):
    worker = JOBS / "health"
    ready = worker.exists() and time.time() - worker.stat().st_mtime < 240
    return JSONResponse(
        {
            "app": "unitok",
            "site": scalar(db, "SELECT v FROM meta WHERE k='site'"),
            "origin": ORIGIN,
            "status": "ready" if ready else "media_offline",
        },
        headers={"X-Unitok-UI": "2"},
        status_code=200 if ready else 503,
    )


@app.get("/api/v1/openapi.json")
def spec():
    params = {
        "post": {
            "operationId": "upload_short",
            "summary": "Upload one video or photo for review",
            "requestBody": {
                "required": True,
                "content": {
                    "multipart/form-data": {
                        "schema": {
                            "type": "object",
                            "required": ["file"],
                            "properties": {
                                "caption": {"type": "string", "maxLength": 400},
                                "file": {"type": "string", "format": "binary"},
                            },
                        }
                    }
                },
            },
            "responses": {
                "201": {
                    "description": "Queued",
                    "content": {
                        "application/json": {"schema": {"$ref": "#/components/schemas/Receipt"}}
                    },
                }
            },
        }
    }
    return {
        "openapi": "3.1.0",
        "info": {"title": "Unitok · публикации", "version": "1.0.0"},
        "servers": [{"url": ORIGIN}],
        "security": [{"agent": []}],
        "components": {
            "securitySchemes": {"agent": {"type": "http", "scheme": "bearer"}},
            "schemas": {
                "Receipt": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "status": {"type": "string", "enum": ["pending", "public"]},
                        "url": {"type": ["string", "null"]},
                    },
                }
            },
        },
        "paths": {
            "/api/v1/posts": params,
            "/api/v1/posts/{id}": {
                "get": {
                    "operationId": "upload_status",
                    "parameters": [
                        {
                            "name": "id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "integer"},
                        }
                    ],
                    "responses": {
                        "200": {
                            "description": "Publication status",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/Receipt"}
                                }
                            },
                        }
                    },
                }
            },
        },
    }


@app.get("/docs")
def docs():
    return HTMLResponse((WEB / "api.html").read_text().replace("{{ORIGIN}}", html.escape(ORIGIN)))


@app.get("/sw.js")
def sw():
    return FileResponse(WEB / "sw.js", media_type="application/javascript")


@app.get("/")
@app.get("/p/{pid}")
def index(pid: int = 0, db=DB):
    page = (WEB / "index.html").read_text()
    if pid:
        p = one(
            db,
            "SELECT p.caption,u.username FROM posts p JOIN users u ON p.uid=u.id WHERE p.id=? AND p.status='public' AND u.disabled=0",
            pid,
        )
        if p:
            desc = html.escape(p["caption"][:150] or "@" + p["username"], quote=True)
            page = page.replace(
                "<!--preview-->",
                f'<meta property="og:description" content="{desc}"><meta property="og:image" content="{ORIGIN}/media/{pid}/cover"><meta property="og:url" content="{ORIGIN}/p/{pid}">',
            )
    return HTMLResponse(page)


app.mount("/static", StaticFiles(directory=WEB), name="web")
