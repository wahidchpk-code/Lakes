"""Annual satellite water-candidate screening for a user-defined AOI.

Outputs GeoJSON, GeoPackage and Shapefile ZIP. Results are screening candidates,
not confirmed glacial lakes; validate against imagery and independent inventories.
"""
from __future__ import annotations
import json, os, tempfile, zipfile, warnings
from datetime import date
from pathlib import Path
import geopandas as gpd
import numpy as np
import odc.stac
import planetary_computer as pc
from pyproj import Transformer
from pystac_client import Client
from rasterio.features import shapes
from shapely.geometry import shape, box, mapping
from shapely.ops import transform as geom_transform, unary_union
from shapely.validation import make_valid

warnings.filterwarnings("ignore")
CAT = Client.open("https://planetarycomputer.microsoft.com/api/stac/v1", modifier=pc.sign_inplace)
OUT = Path("docs/data/annual")
OUT.mkdir(parents=True, exist_ok=True)
START = int(os.getenv("START_YEAR", "2017"))
END = min(int(os.getenv("END_YEAR", str(date.today().year))), date.today().year)
SENSOR = os.getenv("SENSOR", "both").lower()
THRESHOLD = float(os.getenv("MNDWI_T", "0.20"))
MIN_AREA_KM2 = float(os.getenv("MIN_KM2", "0.005"))
MAX_CLOUD = float(os.getenv("MAX_CLOUD", "70"))
RES = 30
DEFAULT_AOI = {"type":"Polygon","coordinates":[[[69,33],[78,33],[78,38],[69,38],[69,33]]]}
TO_AREA = Transformer.from_crs("EPSG:4326", "EPSG:6933", always_xy=True).transform
TO_WGS84 = Transformer.from_crs("EPSG:6933", "EPSG:4326", always_xy=True).transform
TO_6933 = Transformer.from_crs("EPSG:4326", "EPSG:6933", always_xy=True).transform


def load_aoi():
    raw_path = os.getenv("AOI_FILE")
    path = Path(raw_path or "analysis/aoi.geojson")
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("type") == "FeatureCollection":
            geoms = [shape(f["geometry"]) for f in data.get("features", []) if f.get("geometry")]
            if not geoms:
                raise ValueError("AOI FeatureCollection contains no geometries.")
            geom = unary_union(geoms)
        elif data.get("type") == "Feature":
            geom = shape(data["geometry"])
        else:
            geom = shape(data)
    elif raw_path:
        raise FileNotFoundError(f"Requested AOI file does not exist: {path}")
    else:
        geom = shape(DEFAULT_AOI)
    geom = make_valid(geom)
    if geom.is_empty or geom.geom_type not in ("Polygon", "MultiPolygon"):
        raise ValueError("AOI must resolve to a non-empty Polygon or MultiPolygon.")
    minx, miny, maxx, maxy = geom.bounds
    if minx < -180 or maxx > 180 or miny < -90 or maxy > 90:
        raise ValueError("AOI coordinates must be longitude/latitude (EPSG:4326).")
    if geom.area > 100:
        raise ValueError("AOI is too large in geographic degrees; draw a smaller study area.")
    return geom


def tile_bounds(aoi, step=0.5):
    x0, y0, x1, y1 = aoi.bounds
    x = x0
    while x < x1:
        y = y0
        while y < y1:
            tile = box(x, y, min(x + step, x1), min(y + step, y1))
            if aoi.intersects(tile):
                yield tile
            y += step
        x += step


def search_items(bounds, year, collection):
    x0, y0, x1, y1 = bounds
    return list(CAT.search(collections=[collection], bbox=[x0, y0, x1, y1],
        datetime=f"{year}-06-01/{year}-10-31",
        query={"eo:cloud_cover": {"lt": MAX_CLOUD}}).items())


def projected_bbox(bounds):
    x0, y0, x1, y1 = bounds
    corners = [TO_6933(x0, y0), TO_6933(x0, y1), TO_6933(x1, y0), TO_6933(x1, y1)]
    return [min(p[0] for p in corners), min(p[1] for p in corners),
            max(p[0] for p in corners), max(p[1] for p in corners)]


def sentinel_offset(item):
    baseline = item.properties.get("s2:processing_baseline")
    try:
        return 1000.0 if float(str(baseline).replace(".", "", 1)) >= 400 else 0.0
    except (TypeError, ValueError):
        return 0.0


def load_sensor(items, bounds, sensor):
    if not items:
        return None
    pbbox = projected_bbox(bounds)
    greens, swirs, geobox = [], [], None
    for item in items:
        if sensor == "sentinel-2":
            ds = odc.stac.load([item], bands=["B03", "B11", "SCL"],
                               bbox=pbbox, crs="EPSG:6933", resolution=RES)
            clear = ~ds.SCL.isin([0, 1, 3, 8, 9, 10, 11])
            offset = sentinel_offset(item)
            green = ((ds.B03.astype("float32") - offset).clip(min=0) / 10000).where(clear)
            swir = ((ds.B11.astype("float32") - offset).clip(min=0) / 10000).where(clear)
        else:
            ds = odc.stac.load([item], bands=["green", "swir16", "qa_pixel"],
                               bbox=pbbox, crs="EPSG:6933", resolution=RES)
            qa = ds.qa_pixel.astype("uint16")
            bad = (((qa & (1 << 1)) != 0) | ((qa & (1 << 2)) != 0) |
                   ((qa & (1 << 3)) != 0) | ((qa & (1 << 4)) != 0) |
                   ((qa & (1 << 5)) != 0))
            green = (ds.green.astype("float32") * 0.0000275 - 0.2).clip(min=0).where(~bad)
            swir = (ds.swir16.astype("float32") * 0.0000275 - 0.2).clip(min=0).where(~bad)
        if geobox is None:
            geobox = ds.odc.geobox
        greens.append(green.median("time").values)
        swirs.append(swir.median("time").values)
    return np.nanmedian(np.stack(greens), axis=0), np.nanmedian(np.stack(swirs), axis=0), geobox


def polygons_from_composite(green, swir, geobox, aoi, year, sensor):
    valid = np.isfinite(green) & np.isfinite(swir) & ((green + swir) > 0)
    mndwi = np.divide(green - swir, green + swir + 1e-6,
                      out=np.zeros_like(green), where=valid)
    mask = valid & (mndwi > THRESHOLD)
    if not mask.any():
        return []
    out = []
    for geom, value in shapes(mask.astype("uint8"), mask=mask,
                              transform=geobox.transform, connectivity=8):
        if value != 1:
            continue
        poly = make_valid(geom_transform(TO_WGS84, shape(geom))).intersection(aoi)
        if poly.is_empty:
            continue
        parts = list(poly.geoms) if poly.geom_type == "MultiPolygon" else [poly]
        for part in parts:
            if part.geom_type != "Polygon" or part.is_empty:
                continue
            area = geom_transform(TO_AREA, part).area / 1e6
            if area < MIN_AREA_KM2:
                continue
            out.append({"type":"Feature","properties":{
                "year":year,"sensor":sensor,"area_km2":round(area,5),
                "mndwi_threshold":THRESHOLD,
                "method":"MNDWI Jun-Oct scene median; cloud/shadow/snow masked",
                "validation":"screening_unvalidated"},
                "geometry":mapping(part.simplify(0.00008, preserve_topology=True))})
    return out


def add_year_comparison(features):
    indexed = {}
    for feature in features:
        p = feature["properties"]
        indexed.setdefault((p["sensor"], p["year"]), []).append(shape(feature["geometry"]))
    for feature in features:
        p = feature["properties"]
        current = shape(feature["geometry"])
        matches = [g for g in indexed.get((p["sensor"], p["year"] - 1), []) if g.intersects(current)]
        if not matches:
            p["previous_year_area_km2"] = None
            p["area_change_km2"] = None
            p["comparison_note"] = "no_intersecting_candidate_in_previous_year"
            continue
        previous_area = geom_transform(TO_AREA, unary_union(matches).intersection(current)).area / 1e6
        p["previous_year_area_km2"] = round(previous_area, 5)
        p["area_change_km2"] = round(p["area_km2"] - previous_area, 5)
        p["comparison_note"] = "overlapping_same_sensor_candidates; screening_only"


def main():
    if START < 1984 or START > END:
        raise ValueError("Choose years from 1984 through the current year.")
    if SENSOR not in ("both", "sentinel-2", "landsat"):
        raise ValueError("SENSOR must be both, sentinel-2 or landsat.")
    aoi = load_aoi()
    sensors = []
    if SENSOR in ("both", "sentinel-2"):
        sensors.append(("sentinel-2", "sentinel-2-l2a"))
    if SENSOR in ("both", "landsat"):
        sensors.append(("landsat", "landsat-c2-l2"))
    all_features = []
    for year in range(START, END + 1):
        for sensor, collection in sensors:
            features = []
            for tile in tile_bounds(aoi):
                clip = tile.intersection(aoi)
                try:
                    items = search_items(tile.bounds, year, collection)
                    composite = load_sensor(items, tile.bounds, sensor)
                    if composite is not None:
                        features.extend(polygons_from_composite(*composite, clip, year, sensor))
                except Exception as exc:
                    print(f"WARNING {year} {sensor} {tile.bounds}: {exc}", flush=True)
            all_features.extend(features)
            print(f"{year} {sensor}: {len(features)} candidate polygons", flush=True)
    add_year_comparison(all_features)
    fc = {"type":"FeatureCollection","name":"Pakistan glacial lake annual screening",
          "metadata":{"start_year":START,"end_year":END,"sensor":SENSOR,
                      "aoi":mapping(aoi),"generated_utc":date.today().isoformat(),
                      "warning":"Water-candidate polygons only, not confirmed glacial lakes; manual validation required."},
          "features":all_features}
    gj = OUT / "annual_lake_candidates.geojson"
    gj.write_text(json.dumps(fc, separators=(",", ":")), encoding="utf-8")
    if all_features:
        frame = gpd.GeoDataFrame.from_features(all_features, crs="EPSG:4326")
        frame.to_file(OUT / "annual_lake_candidates.gpkg", driver="GPKG", layer="lake_candidates")
        with tempfile.TemporaryDirectory() as td:
            shp = Path(td) / "lake_candidates.shp"
            frame.to_file(shp, driver="ESRI Shapefile", encoding="UTF-8")
            with zipfile.ZipFile(OUT / "annual_lake_candidates_shapefile.zip", "w", zipfile.ZIP_DEFLATED) as archive:
                for path in Path(td).glob("lake_candidates.*"):
                    archive.write(path, path.name)
    print(f"Saved {len(all_features)} candidate polygons to {gj}", flush=True)


if __name__ == "__main__":
    main()
