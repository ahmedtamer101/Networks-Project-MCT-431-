"""Operator web page: HTTP commands + WebSocket live status (Req. I, X).
  GET  /              the page
  GET  /api/status    status as JSON
  POST /api/<action>  set_mode | start | pause | resume | stop   (JSON body, see docs/messages.md)
  GET  /ws            live status (server -> browser only)
Commands are validated by opcmd.py, the same code the MQTT path uses."""
import json
import os

from aiohttp import web, WSMsgType

OP = web.AppKey("op")
CLIENTS = web.AppKey("clients", set)
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
HTTP_CODE = {"accepted": 200, "bad_json": 400, "bad_type": 400, "bad_field": 400, "out_of_range": 400,
             "unauthorized": 401, "bad_state": 409, "device_not_ready": 503, "device_error": 503,
             "device_rejected": 502}


def make_app(op):
    app = web.Application(client_max_size=4096)
    app[OP] = op
    app[CLIENTS] = set()

    async def index(request):
        return web.FileResponse(os.path.join(STATIC, "index.html"), headers={"Cache-Control": "no-cache"})

    async def status(request):
        return web.json_response(op.full_status())

    async def command(request):
        action = request.match_info["action"]
        who = request.remote or "?"
        # A plain HTML form from another web site cannot send application/json without our consent,
        # so requiring it blocks the simplest cross-site tricks.
        if request.content_type != "application/json" and request.can_read_body:
            res = {"status": "rejected", "reason": "bad_json", "detail": "Content-Type must be application/json",
                   "state": op.gw.state}
            op._record("http", who, action, None, res, "")
            return web.json_response(res, status=415)
        try:
            text = await request.text()
        except Exception:
            text = ""
        res = await op.handle_http(action, text, who)
        return web.json_response(res, status=HTTP_CODE.get(res.get("reason") or "accepted", 400))

    async def ws(request):
        sock = web.WebSocketResponse(heartbeat=15)
        await sock.prepare(request)
        app[CLIENTS].add(sock)
        op.log.say(f"WebSocket client connected ({request.remote}), {len(app[CLIENTS])} now")
        try:
            await sock.send_json({"type": "status", **op.full_status()})
            async for msg in sock:       # the browser never sends anything useful; just drain
                if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
        finally:
            app[CLIENTS].discard(sock)
        return sock

    app.add_routes([web.get("/", index), web.get("/api/status", status),
                    web.post("/api/{action}", command), web.get("/ws", ws)])
    return app


async def broadcast(app, payload: dict):
    text = json.dumps(payload, separators=(",", ":"))
    for sock in list(app[CLIENTS]):
        try:
            await sock.send_str(text)
        except Exception:
            app[CLIENTS].discard(sock)
