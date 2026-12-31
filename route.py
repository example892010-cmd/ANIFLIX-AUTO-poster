"""Minimal HTTP health endpoint for Render web services."""

from aiohttp import web

from helper.personal_login_web import routes as personal_login_routes

routes = web.RouteTableDef()


@routes.get("/", allow_head=True)
async def root_route_handler(request):
    return web.json_response({"status": "ok", "service": "ANIFLIX Auto-Rename Bot"})


@routes.get("/health", allow_head=True)
async def health_route_handler(request):
    return web.json_response({"status": "healthy"})


async def web_server():
    app = web.Application(client_max_size=16 * 1024)
    app.add_routes(routes)
    app.add_routes(personal_login_routes)
    return app
