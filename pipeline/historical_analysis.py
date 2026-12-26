"""Annual glacier-lake screening from Sentinel-2 and Landsat C2 L2.

Run with AOI_FILE=analysis/aoi.geojson START_YEAR=2017 END_YEAR=2026.
Outputs annual GeoJSON, GeoPackage and Shapefile ZIP under docs/data/annual/.
This is a screening workflow: validate all boundaries against imagery and reference data.
"""
from __future__ import annotations
import os, json, zipfile, tempfile, warnings
from pathlib import Path
from datetime import date
import numpy as np
import odc.stac
import planetary_computer as pc
from pystac_client import Client
from pyproj import Transformer
from rasterio.features import shapes
from rasterio.transform import from_origin
from shapely.geometry import shape, box, mapping, Polygon, MultiPolygon
from shapely.ops import transform as geom_transform
from shapely.validation import make_valid
import geopandas as gpd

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

def load_aoi():
    path = Path(os.getenv("AOI_FILE", "analysis/aoi.geojson"))
    if path.exists():
        data = json.loads(path.read_text())
        geom = shape(data.get("geometry", data))
    else:
        geom = shape(DEFAULT_AOI)
    geom = make_valid(geom)
    if geom.is_empty or geom.geom_type not in ("Polygon", "MultiPolygon"):
        raise ValueError("AOI must be a valid Polygon or MultiPolygon GeoJSON.")
    if geom.area > 100:
        raise ValueError("AOI is too large in geographic degrees; draw a smaller study area.")
    return geom

def tile_bounds(aoi, step=0.5):
    x0,y0,x1,y1 = aoi.bounds
    x=x0
    while x<x1:
        y=y0
        while y<y1:
            b=box(x,y,min(x+step,x1),min(y+step,y1))
            if aoi.intersects(b):
                yield b
            y+=step
        x+=step

def search_items(bounds, year, collection, start_month="06", end_month="10"):
    x0,y0,x1,y1=bounds
    start=f"{year}-{start_month}-01"
    end=f"{year}-{end_month}-31"
    query={"eo:cloud_cover":{"lt":MAX_CLOUD}}
    return list(CAT.search(collections=[collection], bbox=[x0,y0,x1,y1],
        datetime=f"{start}/{end}", query=query).items())

def load_sensor(items, bbox, sensor):
    if not items: return None
    if sensor=="sentinel-2":
        bands=["B03","B11","SCL"]
        ds=odc.stac.load(items,bands=bands,bbox=projected_bbox,crs="EPSG:6933",resolution=RES,
                         chunks={"x":1024,"y":1024})
        scl=ds.SCL
        # Exclude no-data, saturated, shadow, medium/high cloud, cirrus and snow/ice.
        clear=~scl.isin([0,1,3,8,9,10,11])
        green=(ds.B03.astype("float32")-1000).clip(min=0)/10000
        swir=(ds.B11.astype("float32")-1000).clip(min=0)/10000
        return green.where(clear).median("time").values, swir.where(clear).median("time").values, ds.odc.geobox
    bands=["green","swir16","qa_pixel"]
    ds=odc.stac.load(items,bands=bands,bbox=projected_bbox,crs="EPSG:6933",resolution=RES,
                     chunks={"x":1024,"y":1024})
    qa=ds.qa_pixel.astype("uint16")
    # Landsat C2 QA_PIXEL: dilated cloud, cirrus, cloud, cloud shadow, snow.
    bad=((qa & (1<<1))!=0)|((qa & (1<<2))!=0)|((qa & (1<<3))!=0)|((qa & (1<<4))!=0)|((qa & (1<<5))!=0)
    green=(ds.green.astype("float32")*0.0000275-0.2).clip(min=0)
    swir=(ds.swir16.astype("float32")*0.0000275-0.2).clip(min=0)
    return green.where(~bad).median("time").values, swir.where(~bad).median("time").values, ds.odc.geobox

TO_WGS84 = Transformer.from_crs("EPSG:6933", "EPSG:4326", always_xy=True).transform\n\ndef polygons_from_composite(green, swir, geobox, aoi, year, sensor):
    if green is None or swir is None: return []
    valid=np.isfinite(green)&np.isfinite(swir)&((green+swir)>0)
    mndwi=np.divide(green-swir,green+swir+1e-6,out=np.zeros_like(green),where=valid)
    mask=valid&(mndwi>THRESHOLD)
    if not mask.any(): return []
    transform=geobox.transform
    out=[]
    for geom,val in shapes(mask.astype("uint8"),mask=mask,transform=transform,connectivity=8):
        if val!=1: continue
        p=make_valid(geom_transform(TO_WGS84, shape(geom))).intersection(aoi)
        if p.is_empty: continue
        parts=list(p.geoms) if p.geom_type=="MultiPolygon" else [p]
        for part in parts:
            if part.area==0: continue
            area=geom_transform(TO_AREA,part).area/1e6
            if area<MIN_AREA_KM2: continue
            out.append({"type":"Feature","properties":{"year":year,"sensor":sensor,
                "area_km2":round(area,5),"mndwi_threshold":THRESHOLD,
                "method":"MNDWI annual Jun-Oct median; cloud/shadow/snow masked",
                "validation":"screening_unvalidated"},
                "geometry":mapping(part.simplify(0.00008,preserve_topology=True))})
    return out

def main():
    if START<1984 or START>END: raise ValueError("Choose years from 1984 through current year.")
    if SENSOR not in ("both","sentinel-2","landsat"): raise ValueError("SENSOR must be both, sentinel-2 or landsat.")
    aoi=load_aoi()
    sensors=[]
    if SENSOR in ("both","sentinel-2"): sensors.append(("sentinel-2","sentinel-2-l2a"))
    if SENSOR in ("both","landsat"): sensors.append(("landsat","landsat-c2-l2"))
    all_features=[]
    for year in range(START,END+1):
        for sensor,collection in sensors:
            features=[]
            for tile in tile_bounds(aoi):
                clip=tile.intersection(aoi)
                bbox=tile.bounds
                try:
                    items=search_items(bbox,year,collection)
                    if not items: continue
                    composite=load_sensor(items,bbox,sensor)
                    if composite is None: continue
                    features.extend(polygons_from_composite(*composite,clip,year,sensor))
                except Exception as exc:
                    print(f"WARNING {year} {sensor} {bbox}: {exc}",flush=True)
            all_features.extend(features)
            print(f"{year} {sensor}: {len(features)} candidate polygons",flush=True)
    # Add same-sensor year-to-year area change for spatially overlapping candidates.
    for f in all_features:
        g=shape(f["geometry"]); p=f["properties"]
        prior=[x for x in all_features if x["properties"]["sensor"]==p["sensor"] and
               x["properties"]["year"]==p["year"]-1 and shape(x["geometry"]).intersects(g)]
        p["previous_year_area_km2"]=round(sum(x["properties"]["area_km2"] for x in prior),5) if prior else None
        p["area_change_km2"]=round(p["area_km2"]-p["previous_year_area_km2"],5) if prior else None
    fc={"type":"FeatureCollection","name":"Pakistan glacial lake annual screening",
        "metadata":{"start_year":START,"end_year":END,"sensor":SENSOR,
        "aoi":mapping(aoi),"generated_utc":date.today().isoformat(),
        "warning":"Candidate water polygons only; manual validation required."},
        "features":all_features}
    gj=OUT/"annual_lake_candidates.geojson"
    gj.write_text(json.dumps(fc,separators=(",",":")))
    if all_features:
        frame=gpd.GeoDataFrame.from_features(all_features,crs="EPSG:4326")
        gpkg=OUT/"annual_lake_candidates.gpkg"
        frame.to_file(gpkg,driver="GPKG",layer="lake_candidates")
        with tempfile.TemporaryDirectory() as td:
            shp=Path(td)/"lake_candidates.shp"
            frame.to_file(shp,driver="ESRI Shapefile",encoding="UTF-8")
            with zipfile.ZipFile(OUT/"annual_lake_candidates_shapefile.zip","w",zipfile.ZIP_DEFLATED) as z:
                for p in Path(td).glob("lake_candidates.*"): z.write(p,p.name)
    print(f"Saved {len(all_features)} candidate polygons to {gj}",flush=True)

if __name__=="__main__": main()
