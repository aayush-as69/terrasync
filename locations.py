"""Resolve incident wards from an operator-supplied WGS84 GeoJSON file."""

import json
import os
from functools import cache
from pathlib import Path

from shapely.geometry import Point, shape


@cache
def _boundaries(filename, modified):
    data = json.loads(Path(filename).read_text())
    if data.get("type") != "FeatureCollection":
        raise ValueError("Ward boundaries must be a GeoJSON FeatureCollection.")
    boundaries = []
    for feature in data["features"]:
        ward_id = feature["properties"]["ward_id"]
        geometry = shape(feature["geometry"])
        if type(ward_id) is not int or geometry.geom_type not in ("Polygon", "MultiPolygon") or not geometry.is_valid:
            raise ValueError("Each ward requires a valid polygon and integer ward_id.")
        boundaries.append((ward_id, geometry))
    return boundaries


def matching_wards(latitude, longitude):
    filename = os.getenv("WARD_BOUNDARIES_FILE")
    if not filename or latitude is None or longitude is None:
        return None
    point = Point(longitude, latitude)
    return {
        ward_id for ward_id, geometry in _boundaries(filename, Path(filename).stat().st_mtime_ns)
        if geometry.covers(point)
    }


def ward_boundary_collection():
    """Return operator-supplied ward shapes, if available."""
    from shapely.geometry import mapping

    filename = os.getenv("WARD_BOUNDARIES_FILE")
    boundaries = _boundaries(filename, Path(filename).stat().st_mtime_ns) if filename else []
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"ward_id": ward_id}, "geometry": mapping(geometry)}
        for ward_id, geometry in boundaries
    ]}
