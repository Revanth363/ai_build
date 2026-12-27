import math
import time
from dataclasses import dataclass

import redis

from app.config import settings


@dataclass
class RiderLocation:
    rider_id: str
    lat: float
    lng: float
    updated_at: float


_rider_locations: dict[str, RiderLocation] = {}
_redis_client: redis.Redis | None = None


def _get_redis() -> redis.Redis | None:
    global _redis_client
    if not settings.redis_url:
        return None
    if _redis_client is None:
        _redis_client = redis.from_url(settings.redis_url, decode_responses=True)
    return _redis_client


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def update_rider_location(rider_id: str, lat: float, lng: float) -> RiderLocation:
    now = time.time()
    r = _get_redis()
    if r is not None:
        pipe = r.pipeline()
        pipe.geoadd("riders:geo", (lng, lat, rider_id))
        pipe.setex(f"rider:online:{rider_id}", settings.rider_offline_seconds, f"{lat},{lng},{now}")
        pipe.execute()
    loc = RiderLocation(rider_id=rider_id, lat=lat, lng=lng, updated_at=now)
    _rider_locations[rider_id] = loc
    return loc


def get_rider_location(rider_id: str) -> RiderLocation | None:
    r = _get_redis()
    if r is not None:
        val = r.get(f"rider:online:{rider_id}")
        if not val:
            return None
        lat_s, lng_s, ts_s = val.split(",", 2)
        return RiderLocation(rider_id=rider_id, lat=float(lat_s), lng=float(lng_s), updated_at=float(ts_s))

    loc = _rider_locations.get(rider_id)
    if not loc:
        return None
    if time.time() - loc.updated_at > settings.rider_offline_seconds:
        return None
    return loc


def is_rider_online(rider_id: str) -> bool:
    return get_rider_location(rider_id) is not None


def find_nearest_online_riders(
    target_lat: float,
    target_lng: float,
    radius_km: float | None = None,
    exclude_ids: set[str] | None = None,
) -> list[tuple[str, float]]:
    """Return [(rider_id, distance_km)] sorted by distance ascending for online riders."""
    max_dist = radius_km if radius_km is not None else settings.dispatch_radius_km
    excluded = exclude_ids or set()

    r = _get_redis()
    if r is not None:
        hits = r.georadius("riders:geo", target_lng, target_lat, max_dist, unit="km", withdist=True, sort="ASC")
        results: list[tuple[str, float]] = []
        for rider_id, dist in hits:
            if rider_id in excluded:
                continue
            if r.exists(f"rider:online:{rider_id}"):
                results.append((rider_id, float(dist)))
        return results

    now = time.time()
    max_age = settings.rider_offline_seconds
    results = []
    for rider_id, loc in list(_rider_locations.items()):
        if rider_id in excluded:
            continue
        if now - loc.updated_at > max_age:
            continue
        dist = haversine_km(target_lat, target_lng, loc.lat, loc.lng)
        if dist <= max_dist:
            results.append((rider_id, dist))

    results.sort(key=lambda item: item[1])
    return results


def estimate_eta_minutes(
    from_lat: float,
    from_lng: float,
    to_lat: float,
    to_lng: float,
    speed_kmh: float = 25.0,
) -> int:
    dist_km = haversine_km(from_lat, from_lng, to_lat, to_lng)
    minutes = (dist_km / speed_kmh) * 60.0
    return max(1, int(math.ceil(minutes)))
