from hmac import compare_digest

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from wanwan.modules.catalog.snapshot import ToplistSnapshotService, ToplistUnavailable

router = APIRouter()


@router.get("/internal/catalog/netease-hot")
async def netease_hot(request: Request) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    authorization = request.headers.get("Authorization", "").encode("utf-8")
    if not compare_digest(authorization, request.app.state.catalog_authorization):
        return JSONResponse({"error": "需要服务授权"}, status_code=401, headers=headers)

    service: ToplistSnapshotService = request.app.state.catalog_snapshot_service
    try:
        snapshot = await service.read()
    except ToplistUnavailable:
        return JSONResponse({"error": "获取热榜失败"}, status_code=502, headers=headers)

    headers.update(
        {
            "X-Wanwan-Toplist-Date": snapshot.date.isoformat(),
            "X-Wanwan-Toplist-Updated-At": snapshot.updated_at.isoformat(),
            "X-Wanwan-Toplist-Fresh": "1" if snapshot.fresh else "0",
        }
    )
    return JSONResponse(
        snapshot.toplist.model_dump(mode="json", exclude_none=True), headers=headers
    )
