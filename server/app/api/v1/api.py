from fastapi import APIRouter

from app.api.v1.endpoints import admin, admin_players, admin_server, auth, launcher, mods, packs, players, session

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(session.router)
api_router.include_router(mods.router)
api_router.include_router(packs.router)
api_router.include_router(packs.admin)
api_router.include_router(launcher.router)
api_router.include_router(players.router)
api_router.include_router(admin.router)
api_router.include_router(admin_server.router)
api_router.include_router(admin_players.router)
