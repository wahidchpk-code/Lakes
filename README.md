# Pakistan Glacial Lake Observatory (auto-updating)

> `docs/data/lakes.json` in this repository is sample demonstration data unless the workflow explicitly replaces it
> with a real run. Do not cite sample areas as measured lake observations.

Detects glacial lakes from **Sentinel-2 time series** (free, via Microsoft Planetary Computer, no account/API key) and
shows them on a web dashboard. GitHub updates everything automatically every month.

## One-time setup (about 10 minutes)
1. Create a free account at github.com, then **New repository** (public), e.g. `pk-glacial-lakes`.
2. Upload everything in this folder (keep the folder structure, including the hidden `.github` folder).
3. Repo **Settings → Pages → Build from branch → `main` / `/docs` → Save**. Your dashboard URL appears there.
4. Repo **Actions** tab → **Update glacial lakes → Run workflow**, set months to `13` for the first run (needed so each lake has a same-month comparison from a year earlier).
   Takes roughly 1-5 hours. When finished, `docs/data/lakes.json` is replaced with real detections (sample banner disappears).
5. Done. It runs by itself on the 5th of every month.

## Weekly instead of monthly
Edit the cron line in `.github/workflows/update.yml` to `"0 3 * * 1"` and keep `months` at 2.
(Clouds mean most lakes only get a clean reading about once a month in summer; winter snow cover limits detection.)

## Settings (env vars in the workflow or defaults in `pipeline/extract_lakes.py`)
`AOI` area (default: northern Pakistan glacier belt 69-78E, 33-38N; adjust `AOI` for custom coverage), `MNDWI_T` (0.2), `MIN_ELEV` (2000 m),
`MAX_SLOPE` (8°), `MIN_KM2` (0.005). To cover southern/eastern high areas, widen `AOI`.

## Method
Monthly cloud-masked (SCL) median composite -> MNDWI=(Green-SWIR1)/(Green+SWIR1) -> threshold -> Copernicus DEM mask
(elevation, slope) -> connected components = lakes -> area per month. Lakes are matched to earlier runs within ~300 m.

The dashboard also includes on-demand browser extraction: select a mapped lake or click any map point, choose a start/end year and a month,
and it searches Microsoft Planetary Computer Sentinel-2 L2A scenes, reads the signed COG assets, and applies MNDWI.
Compare multiple years side by side on the satellite map and export all extracted polygons as GeoJSON or a Shapefile ZIP (SHP/SHX/DBF/PRJ). Browser polygons are screening outputs and must be inspected against the corresponding imagery; shadows, snow/ice,
turbid water and clouds can produce false boundaries.

## Known limits
- Lakes crossing a 0.5° processing block edge can be split in two; ice-covered or turbid lakes can be missed; cast shadows,
  and wet debris may give false lakes. Review results before operational use.
- Hazard level is a simple growth proxy, not a GLOF risk model.

## GLOF risk score and regions
Each lake gets a 0-100 **screening index** (Low < 35, Medium 35-60, High >= 60) in `pipeline/risk.py`:
area growth year-on-year (30%), ice/glacier proximity within 1.5 km, from Sentinel-2 snow/ice class in Jul-Oct (20%),
surrounding slope (15%), dam type (20%), lake size (15%). Missing inputs are skipped and the rest re-weighted.
- **Dam type** cannot be detected reliably from imagery. Add known lakes to `docs/data/lake_attributes.csv`
  (`name,lat,lon,dam_type` with moraine / ice / landslide / bedrock; matched within ~1 km). Unlisted lakes count as "unknown" (0.5).
- **Regions** (Gilgit-Baltistan, Khyber Pakhtunkhwa, Azad Kashmir) come from open geoBoundaries data fetched at each run; if
  that download fails, lakes show no region until the next run. Boundaries are indicative only.
- Not included: lake volume/depth, downstream villages and infrastructure, glacier surge status. This is a prioritisation tool, not a hazard assessment.


## Date-range comparison and downloads
Use the Live Sentinel-2 panel to choose a map point or lake, a month, and an inclusive year range (2017 through the current year). Each available year's least-cloudy Sentinel-2 L2A scene for that month is processed; missing scenes are reported. Polygons for all successful years are overlaid on the imagery and include year, month, area, scene ID, and gained/lost area attributes. Download the full comparison as GeoJSON or Shapefile ZIP. These are on-demand screening results, not validated official lake boundaries.

## Annual GIS workbench

Open `docs/annual.html` (linked from the main dashboard) to draw or upload a Polygon/MultiPolygon AOI, select a year interval and sensor, toggle annual layers, inspect polygon attributes, view annual area summaries, and export visible GeoJSON. To run a custom AOI, save the GeoJSON as `analysis/aoi.geojson` in the repository (or edit the workflow's AOI file input), then run **Actions → Update glacial lakes → Run workflow**, enable `historical`, and choose years and sensor. The workflow creates GeoJSON, GeoPackage and Shapefile ZIP outputs; annual GeoJSON is committed under `docs/data/annual/` for GitHub Pages, and all formats are also uploaded as a workflow artifact.

The annual workflow is a first-pass water-candidate screening method using Jun–Oct composites. Sentinel-2 SCL masking excludes cloud, shadow and snow/ice classes; Landsat Collection 2 Level-2 QA_PIXEL masks cloud, cirrus, shadow and snow. It does not yet apply a DEM-based glacier-lake classifier or field validation, so results may include ordinary alpine water bodies and residual false positives. Sensor-specific areas are not directly interchangeable; compare within the same sensor and review source imagery. For very large AOIs and long date ranges, split processing into smaller regions/time windows to stay within GitHub Actions runtime and artifact limits.
