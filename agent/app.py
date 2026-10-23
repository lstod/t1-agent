"""TierOne agent API.

The routes create conversations, stream agent turns as server-sent events, and return a full
record of each conversation. They talk to whichever AgentRuntime the config names.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterator
from contextlib import asynccontextmanager

from fastapi import Body, FastAPI
from fastapi.responses import JSONResponse, StreamingResponse

from agent import codehash, db, runtime
from agent import config as agent_config

log = logging.getLogger("agent")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(),
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")

# The code this process is running, which a later edit on disk doesn't change.
CODE_SHA256 = codehash.code_sha256()


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool = db.open_pool()
    applied = db.migrate(pool)
    if applied:
        log.info("applied migrations %s", applied)
    db.init_store(pool)
    runtime.prepare_builtin()
    app.state.ready = True
    yield
    pool.close()


app = FastAPI(title="TierOne agent", lifespan=lifespan)


def error(status: int, code: str, **extra) -> JSONResponse:
    return JSONResponse({"error": code, **extra}, status_code=status)


@app.get("/healthz")
def healthz():
    if not getattr(app.state, "ready", False):
        return error(503, "starting")
    return {"status": "ok"}


@app.post("/conversations", status_code=201)
def create_conversation(body: dict | None = Body(default=None)):
    body = body or {}
    overrides = body.get("overrides")
    if overrides is not None and os.environ.get("AGENT_ALLOW_OVERRIDES") != "1":
        return error(403, "overrides_disabled")
    if overrides is not None and not isinstance(overrides, dict):
        return error(400, "bad_overrides")
    scenario = body.get("scenario")
    if scenario is not None and not isinstance(scenario, str):
        return error(400, "bad_scenario")
    run_id = body.get("run_id")
    if run_id is not None and not (isinstance(run_id, str) and 1 <= len(run_id) <= 100):
        return error(400, "bad_run_id")
    try:
        cfg = agent_config.load(overrides or None)
    except agent_config.OverrideError as e:
        return error(400, e.error, key=e.key)
    name = cfg.data.get("runtime")
    if not isinstance(name, str) or not runtime.known(name):
        return error(400, "unknown_runtime")
    rt = runtime.get_runtime(name)
    store = db.store()
    cid = store.create_conversation(name, cfg.data, cfg.hash, scenario, run_id)
    rt.start(cid, cfg)
    return {"id": cid, "runtime": name, "config_hash": cfg.hash, "code_sha256": CODE_SHA256, "status": "active"}


def sse(event: runtime.Event) -> str:
    return f"event: {event.type}\ndata: {json.dumps(event.data, default=str)}\n\n"


@app.post("/conversations/{cid}/messages")
def send_message(cid: str, body: dict = Body(...)):
    store = db.store()
    conv = store.conversation(cid)
    if conv is None:
        return error(404, "unknown_conversation")
    if conv["status"] == "handed_off":
        return error(409, "conversation_closed")
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        return error(400, "text_required")
    rt = runtime.get_runtime(conv["runtime"])

    def stream() -> Iterator[str]:
        try:
            for event in rt.send(cid, text):
                yield sse(event)
                if event.type == "done":
                    return
            yield sse(runtime.Event("done", {"status": store.conversation(cid)["status"]}))
        except Exception as e:  # noqa: BLE001 - the stream must still end with one done
            log.exception("turn failed for conversation %s", cid)
            yield sse(runtime.Event("done", {"status": "error", "error": type(e).__name__}))

    return StreamingResponse(stream(), media_type="text/event-stream")


@app.get("/conversations/{cid}")
def get_conversation(cid: str):
    record = db.store().record(cid)
    if record is None:
        return error(404, "unknown_conversation")
    return JSONResponse(json.loads(json.dumps(record, default=str)))
