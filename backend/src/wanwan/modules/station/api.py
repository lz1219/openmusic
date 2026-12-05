from fastapi import APIRouter, Request, Response

from wanwan.modules.station.models import StationSelection

router = APIRouter(prefix="/api")


@router.get("/station-selection")
def station_selection(request: Request, response: Response) -> StationSelection:
    response.headers["Cache-Control"] = (
        f"public, max-age={request.app.state.station_max_age}"
    )
    return request.app.state.read_station_selection()
