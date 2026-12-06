import os
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial
from pathlib import Path

import httpx2
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from redis import Redis

from wanwan.infrastructure.postgres import create_pool
from wanwan.modules.accounts.email_code_api import (
    EmailCodeEndpoint,
)
from wanwan.modules.accounts.email_code_api import (
    router as email_code_router,
)
from wanwan.modules.accounts.email_code_setup import (
    EmailCodeSettings,
    create_account_endpoints,
)
from wanwan.modules.accounts.github_oauth import router as github_oauth_router
from wanwan.modules.accounts.session_api import AccountSessionEndpoint, bootstrap_router
from wanwan.modules.accounts.session_api import router as account_session_router
from wanwan.modules.admin.api import AdminEndpoint
from wanwan.modules.admin.api import router as admin_router
from wanwan.modules.admin.credentials import AdminSettings
from wanwan.modules.admin.session import AdminSession
from wanwan.modules.admin.station import AdminStation
from wanwan.modules.catalog.api import meting_router
from wanwan.modules.catalog.api import router as catalog_router
from wanwan.modules.catalog.browser_api import router as browser_catalog_router
from wanwan.modules.catalog.media import RedisMediaTickets
from wanwan.modules.catalog.setup import (
    curated_playlist_ids,
    open_catalog,
    open_curated_playlists,
    open_meting_catalog,
    open_playlist_details,
    public_meting_settings,
)
from wanwan.modules.library.api import FavoritesEndpoint
from wanwan.modules.library.api import router as favorites_router
from wanwan.modules.library.playlist_api import PlaylistsEndpoint
from wanwan.modules.library.playlist_api import router as playlists_router
from wanwan.modules.library.playlists import PostgresPlaylists
from wanwan.modules.library.repository import PostgresFavorites
from wanwan.modules.memberships.api import mutations_router
from wanwan.modules.memberships.api import router as memberships_router
from wanwan.modules.memberships.repository import MembershipRepository
from wanwan.modules.memberships.service import MembershipMutations
from wanwan.modules.memberships.setup import (
    MembershipWriteSettings,
    open_membership_writer,
)
from wanwan.modules.rooms.api import router as rooms_router
from wanwan.modules.rooms.chat import RoomChat
from wanwan.modules.rooms.lobby import RoomLobby
from wanwan.modules.rooms.presence import RoomPresence
from wanwan.modules.rooms.presence_store import RedisRoomPresence
from wanwan.modules.rooms.realtime import RealtimeDispatcher, RealtimeRooms
from wanwan.modules.rooms.repository import RoomRepository
from wanwan.modules.rooms.service import RoomService
from wanwan.modules.site.api import router as site_router
from wanwan.modules.station.api import router as station_router
from wanwan.modules.station.models import load_snapshot
from wanwan.modules.station.repository import StationUnavailable, read_selection
from wanwan.modules.station.service import (
    PUBLIC_FRESHNESS_SECONDS,
    STATION_CACHE_SECONDS,
    StationSelectionCache,
)
from wanwan.settings import get_station_snapshot_path


def create_app(
    snapshot_path: Path | None = None,
    *,
    database_url: str | None = None,
    email_code_endpoint: EmailCodeEndpoint | None = None,
    account_session_endpoint: AccountSessionEndpoint | None = None,
    favorites_endpoint: FavoritesEndpoint | None = None,
    playlists_endpoint: PlaylistsEndpoint | None = None,
    membership_repository: MembershipRepository | None = None,
    membership_mutations: MembershipMutations | None = None,
    room_service: RoomService | None = None,
    room_presence: RoomPresence | None = None,
    room_chat: RoomChat | None = None,
    room_lobby: RoomLobby | None = None,
    media_tickets: RedisMediaTickets | None = None,
    browser_catalog_limit: Callable[[str, str], int] | None = None,
    audio_client: httpx2.AsyncClient | None = None,
) -> FastAPI:
    catalog_token = os.environ.get("WANWAN_INTERNAL_CATALOG_TOKEN", "").strip()
    admin_settings = AdminSettings.from_environment()
    if catalog_token and (len(catalog_token) < 32 or not catalog_token.isascii()):
        raise ValueError(
            "WANWAN_INTERNAL_CATALOG_TOKEN must contain at least 32 ASCII characters"
        )
    email_code_settings = (
        EmailCodeSettings.from_environment() if email_code_endpoint is None else None
    )
    realtime_enabled = os.environ.get("WANWAN_REALTIME_ENABLED") == "1"
    playlists_enabled = os.environ.get("WANWAN_PLAYLISTS_ENABLED") == "1"
    rooms_enabled = os.environ.get("WANWAN_ROOMS_ENABLED") == "1"
    if (rooms_enabled or room_service is not None) and not realtime_enabled:
        raise ValueError("Shared rooms require realtime sessions")
    if room_presence is not None and room_service is None:
        raise ValueError("Room presence requires the room service")
    if room_chat is not None and room_presence is None:
        raise ValueError("Room chat requires room presence")
    if room_lobby is not None and room_service is None:
        raise ValueError("Room lobby requires the room service")
    realtime: RealtimeRooms | None = None
    browser_catalog_enabled = os.environ.get("WANWAN_BROWSER_CATALOG_ENABLED") == "1"
    playlist_ids = curated_playlist_ids() if browser_catalog_enabled else ()
    meting_settings = (
        public_meting_settings() if catalog_token or browser_catalog_enabled else None
    )
    if browser_catalog_enabled and meting_settings is None:
        raise ValueError("The browser catalog requires public Meting settings")
    membership_writer = (
        MembershipWriteSettings.from_environment()
        if membership_mutations is None
        else None
    )
    membership_reader = os.environ.get("WANWAN_MEMBERSHIP_READER_ENABLED") == "1"
    if (membership_reader or membership_writer is not None) and (
        email_code_settings is None or email_code_settings.session_site_key is None
    ):
        raise ValueError("The membership reader requires device sessions")

    @asynccontextmanager
    async def open_storage(application: FastAPI) -> AsyncIterator[None]:
        connection_string = database_url
        if connection_string is None and snapshot_path is None:
            connection_string = os.environ.get("WANWAN_DATABASE_URL")
        if connection_string:
            pool = create_pool(connection_string)
            await run_in_threadpool(pool.open)
            admin_redis = None
            try:
                read_from_database = partial(read_selection, pool)
                cache = StationSelectionCache(read_from_database)
                await run_in_threadpool(cache.read)
                application.state.check_station_selection = read_from_database
                application.state.read_station_selection = cache.read
                application.state.station_max_age = (
                    PUBLIC_FRESHNESS_SECONDS - STATION_CACHE_SECONDS
                )
                if admin_settings is not None:
                    station = AdminStation(pool, cache)
                    await run_in_threadpool(station.require_schema)
                    admin_redis = Redis.from_url(
                        admin_settings.redis_url,
                        socket_connect_timeout=3,
                        socket_timeout=3,
                        max_connections=4,
                    )
                    await run_in_threadpool(admin_redis.ping)
                    application.state.admin_endpoint = AdminEndpoint(
                        AdminSession(admin_redis, admin_settings), station
                    )
                if email_code_settings is not None:
                    with create_account_endpoints(email_code_settings, pool) as (
                        code,
                        sessions,
                        limiter,
                        redis,
                        github_oauth,
                    ):
                        application.state.email_code_endpoint = code
                        if sessions is not None:
                            application.state.account_session_endpoint = sessions
                            application.state.password_reset_endpoint = (
                                EmailCodeEndpoint(
                                    sessions.origin,
                                    limiter.reserve_password_reset_code,
                                    sessions.verify_challenge,
                                    sessions.auth.request_password_reset,
                                )
                            )
                            application.state.favorites_endpoint = FavoritesEndpoint(
                                PostgresFavorites(pool), limiter.reserve_library
                            )
                            if playlists_enabled and playlists_endpoint is None:
                                playlists = PostgresPlaylists(pool)
                                await run_in_threadpool(playlists.require_schema)
                                application.state.playlists_endpoint = (
                                    PlaylistsEndpoint(
                                        playlists, limiter.reserve_library
                                    )
                                )
                            if browser_catalog_enabled:
                                application.state.browser_media_tickets = (
                                    media_tickets
                                    if media_tickets is not None
                                    else RedisMediaTickets(redis)
                                )
                                application.state.browser_catalog_limit = (
                                    browser_catalog_limit
                                    if browser_catalog_limit is not None
                                    else limiter.reserve_catalog
                                )
                            if rooms_enabled and room_service is None:
                                room_repository = RoomRepository(pool)
                                await run_in_threadpool(room_repository.require_schema)
                                application.state.room_service = RoomService(
                                    room_repository,
                                    limiter.reserve_room,
                                    limiter.reserve_room_action,
                                )
                                presence_store = RedisRoomPresence(redis)
                                application.state.room_presence = RoomPresence(
                                    presence_store, room_repository
                                )
                                application.state.room_lobby = RoomLobby(
                                    pool, presence_store
                                )
                                application.state.room_lobby_limit = (
                                    limiter.reserve_room_lobby
                                )
                                chat = RoomChat(pool)
                                await run_in_threadpool(chat.require_schema)
                                application.state.room_chat = chat
                            if membership_reader or membership_writer is not None:
                                application.state.membership_repository = (
                                    MembershipRepository(pool)
                                )
                            if github_oauth is not None:
                                application.state.github_oauth_endpoint = github_oauth
                        if membership_writer is None:
                            yield
                        else:
                            async with open_membership_writer(
                                pool, membership_writer
                            ) as writer:
                                application.state.membership_mutations = writer
                                yield
                else:
                    yield
            finally:
                if admin_redis is not None:
                    await run_in_threadpool(admin_redis.close)
                await run_in_threadpool(pool.close)
            return

        if email_code_settings is not None:
            raise RuntimeError("WANWAN_DATABASE_URL is required for email codes")
        if admin_settings is not None:
            raise RuntimeError("WANWAN_DATABASE_URL is required for the admin service")
        path = snapshot_path or get_station_snapshot_path()
        try:
            selection = await run_in_threadpool(load_snapshot, path)
        except (OSError, ValidationError):
            raise RuntimeError(
                "Unable to load a valid station selection snapshot"
            ) from None
        application.state.read_station_selection = lambda: selection
        application.state.check_station_selection = (
            application.state.read_station_selection
        )
        application.state.station_max_age = PUBLIC_FRESHNESS_SECONDS
        yield

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as resources:
            await resources.enter_async_context(open_storage(application))
            if playlists_enabled and not hasattr(
                application.state, "playlists_endpoint"
            ):
                raise RuntimeError(
                    "Personal playlists require device sessions and Flyway V12"
                )
            if rooms_enabled and not hasattr(application.state, "room_service"):
                raise RuntimeError("Shared rooms require PostgreSQL and Redis")
            if realtime is not None:
                realtime.start()
                resources.push_async_callback(realtime.close)
            if catalog_token or browser_catalog_enabled:
                application.state.catalog_snapshot_service = (
                    await resources.enter_async_context(open_catalog())
                )
            if meting_settings is not None:
                application.state.meting_catalog = await resources.enter_async_context(
                    open_meting_catalog(meting_settings)
                )
            if browser_catalog_enabled:
                if not all(
                    hasattr(application.state, key)
                    for key in (
                        "account_session_endpoint",
                        "browser_media_tickets",
                        "browser_catalog_limit",
                    )
                ):
                    raise RuntimeError(
                        "The browser catalog requires device sessions and Redis"
                    )
                details = await resources.enter_async_context(open_playlist_details())
                application.state.netease_playlist_details = details
                application.state.curated_playlist_ids = frozenset(playlist_ids)
                application.state.curated_playlist_snapshots = (
                    await resources.enter_async_context(
                        open_curated_playlists(playlist_ids, details)
                    )
                    if playlist_ids
                    else None
                )
                application.state.browser_audio_client = (
                    audio_client
                    if audio_client is not None
                    else await resources.enter_async_context(
                        httpx2.AsyncClient(
                            trust_env=False,
                            limits=httpx2.Limits(
                                max_connections=4, max_keepalive_connections=2
                            ),
                            timeout=httpx2.Timeout(8, pool=2),
                        )
                    )
                )
            yield

    application = FastAPI(
        lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    application.include_router(site_router)
    application.include_router(station_router)
    if admin_settings is not None:
        application.include_router(admin_router)
    if catalog_token:
        application.state.catalog_authorization = f"Bearer {catalog_token}".encode()
        application.include_router(catalog_router)
    if catalog_token and meting_settings is not None:
        application.state.meting_configuration_proof = (
            meting_settings.configuration_proof(catalog_token).encode()
        )
        application.include_router(meting_router)
    if browser_catalog_enabled:
        application.include_router(browser_catalog_router)
        if media_tickets is not None:
            application.state.browser_media_tickets = media_tickets
        if browser_catalog_limit is not None:
            application.state.browser_catalog_limit = browser_catalog_limit
    if email_code_endpoint is not None:
        application.state.email_code_endpoint = email_code_endpoint
    if email_code_endpoint is not None or email_code_settings is not None:
        application.include_router(email_code_router)
    if account_session_endpoint is not None:
        application.state.account_session_endpoint = account_session_endpoint
    configured_sessions = (
        email_code_settings is not None
        and email_code_settings.session_site_key is not None
    )
    if realtime_enabled:
        if account_session_endpoint is not None:
            origin = account_session_endpoint.origin
        elif configured_sessions and email_code_settings is not None:
            origin = email_code_settings.origin
        else:
            raise ValueError("Realtime rooms require device sessions")
        realtime = RealtimeRooms(application, origin)
        application.state.close_room_session = realtime.close_account_session
        application.state.close_room_account_generation = (
            realtime.close_account_generation
        )
        application.add_middleware(
            RealtimeDispatcher, transport=realtime.transport, origin=origin
        )
    if room_service is not None:
        application.state.room_service = room_service
    if room_presence is not None:
        application.state.room_presence = room_presence
    if room_chat is not None:
        application.state.room_chat = room_chat
    if room_lobby is not None:
        application.state.room_lobby = room_lobby
    if rooms_enabled or room_service is not None:
        application.include_router(rooms_router)
    if account_session_endpoint is not None or configured_sessions:
        application.include_router(account_session_router)
        application.include_router(bootstrap_router)
        if email_code_settings is not None and email_code_settings.github is not None:
            application.include_router(github_oauth_router)
    if favorites_endpoint is not None:
        if account_session_endpoint is None:
            raise ValueError("Favorites require account sessions")
        application.state.favorites_endpoint = favorites_endpoint
    if favorites_endpoint is not None or configured_sessions:
        application.include_router(favorites_router)
    if playlists_endpoint is not None:
        if account_session_endpoint is None:
            raise ValueError("Personal playlists require account sessions")
        application.state.playlists_endpoint = playlists_endpoint
    if playlists_enabled or playlists_endpoint is not None:
        application.include_router(playlists_router)
    if membership_repository is not None:
        if account_session_endpoint is None:
            raise ValueError("Memberships require account sessions")
        application.state.membership_repository = membership_repository
    if membership_mutations is not None:
        if membership_repository is None or account_session_endpoint is None:
            raise ValueError(
                "Membership mutations require a repository and account sessions"
            )
        application.state.membership_mutations = membership_mutations
    if (
        membership_reader
        or membership_repository is not None
        or membership_writer is not None
    ):
        application.include_router(memberships_router)
    if membership_mutations is not None or membership_writer is not None:
        application.include_router(mutations_router)

    @application.exception_handler(StationUnavailable)
    async def station_unavailable(
        _request: Request, _error: StationUnavailable
    ) -> JSONResponse:
        return JSONResponse(
            {"detail": "选曲暂不可用"},
            status_code=503,
            headers={"Cache-Control": "no-store"},
        )

    @application.get("/api/health")
    def health(request: Request) -> dict[str, bool]:
        request.app.state.check_station_selection()
        return {"ok": True}

    return application
