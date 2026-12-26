(function () {
  "strict";
  const STAC = "https://planetarycomputer.microsoft.com/api/stac/v1";
  const SAS = "https://planetarycomputer.microsoft.com/api/sas/v1/sign";
  const state = { point: null, marker: null, results: [], polygonLayers: [] };

  function esc(value) {
    return String(value).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function injectUI() {
    if (document.querySelector("#live-extraction")) return;
    const panel = document.createElement("section");
    panel.id = "live-extraction";
    panel.className = "card";
    panel.style.margin = "12px 18px";
    panel.innerHTML = `
      <h2>Live Sentinel-2 lake extraction</h2>
      <p class="mu">Select a lake in the list or click the map to choose a point. Sentinel-2 imagery is downloaded live from Microsoft Planetary Computer.</p>
      <div class="tools">
        <input id="live-point" placeholder="Point: click map or select lake" readonly>
        <label>From year <input id="live-from" type="number" min="2017" max="2026" value="2020"></label><label>To year <input id="live-to" type="number" min="2017" max="2026" value="2026"></label>
        <input id="live-month" type="number" min="1" max="12" value="8" title="Month">
        <button id="live-run">Extract selected years</button>
        <button id="live-geojson" disabled>GeoJSON</button>
        <button id="live-csv" disabled>CSV</button>
      </div>
      <div id="live-status" class="mu"></div>
      <div id="live-results"></div>`;
    document.querySelector("main").insertAdjacentElement("afterend", panel);
  }

  function setPoint(lat, lon, label) {
    const app = window.__lakeApp;
    state.point = { lat, lon };
    document.querySelector("#live-point").value = `${label ? esc(label) + " — " : ""}${lat.toFixed(5)}, ${lon.toFixed(5)}`;
    if (state.marker) app.map.removeLayer(state.marker);
    state.marker = L.circleMarker([lat, lon], { radius: 7, color: "#fff", weight: 2, fillColor: "#d9480f", fillOpacity: 1 }).addTo(app.map);
  }

  function lakePointFromId(id) {
    const app = window.__lakeApp;
    if (!app || typeof D === "undefined") return null;
    const lake = D.lakes.find(x => x.id === id);
    return lake ? lake : null;
  }

  async function signedHref(href) {
    const r = await fetch(`${SAS}?href=${encodeURIComponent(href)}`);
    if (!r.ok) throw new Error(`Asset signing failed (${r.status})`);
    const j = await r.json();
    return j.href || j;
  }

  async function stacItem(year, month, point) {
    const radius = 0.018;
    const start = `${year}-${String(month).padStart(2, "0")}-01`;
    const endDate = new Date(year, month, 0);
    const end = `${year}-${String(month).padStart(2, "0")}-${String(endDate.getDate()).padStart(2, "0")}`;
    const body = {
      collections: ["sentinel-2-l2a"],
      intersects: { type: "Point", coordinates: [point.lon, point.lat] },
      datetime: `${start}/${end}`,
      limit: 100,
      sortby: [{ field: "properties.datetime", direction: "desc" }]
    };
    const r = await fetch(`${STAC}/search`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
    if (!r.ok) throw new Error(`STAC search failed (${r.status})`);
    const j = await r.json();
    const items = (j.features || [])
      .filter(x => x.assets && x.assets.B03 && x.assets.B11)
      .sort((a,b) => (a.properties["eo:cloud_cover"] ?? 100) - (b.properties["eo:cloud_cover"] ?? 100));
    if (!items.length) throw new Error(`No suitable Sentinel-2 L2A scene for ${year}-${String(month).padStart(2, "0")} near the selected point`);
    return items[0];
  }

  function utmFor(lon, lat) {
    const zone = Math.floor((lon + 180) / 6) + 1;
    const epsg = lat >= 0 ? 32600 + zone : 32700 + zone;
    const def = `+proj=utm +zone=${zone} ${lat < 0 ? "+south " : ""}+datum=WGS84 +units=m +no_defs`;
    if (!proj4.defs[`EPSG:${epsg}`]) proj4.defs(`EPSG:${epsg}`, def);
    return { epsg, from: `EPSG:${epsg}`, to: "EPSG:4326" };
  }

  async function openSigned(url) {
    const href = await signedHref(url);
    return window.GeoTIFF.fromUrl(href);
  }

  function imageWindow(image, bounds, epsg) {
    const box = image.getBoundingBox();
    const res = image.getResolution();
    const rx = Math.abs(res[0]), ry = Math.abs(res[1]);
    const xs = bounds.map(p => proj4(`EPSG:${epsg}`, `EPSG:${epsg}`, [p[0], p[1]])[0]);
    return [
      Math.max(0, Math.floor((Math.min(...xs) - box[0]) / rx)),
      Math.max(0, Math.floor((box[3] - Math.max(...bounds.map(p => p[1]))) / ry)),
      Math.min(image.getWidth(), Math.ceil((Math.max(...xs) - box[0]) / rx)),
      Math.min(image.getHeight(), Math.ceil((box[3] - Math.min(...bounds.map(p => p[1]))) / ry))
    ];
  }

  async function extractOne(item, point) {
    const crs = utmFor(point.lon, point.lat);
    const lonLat = proj4("EPSG:4326", crs.from);
    const c = lonLat.forward([point.lon, point.lat]);
    const radius = 1600;
    const minx = c[0] - radius, miny = c[1] - radius, maxx = c[0] + radius, maxy = c[1] + radius;
    const greenTiff = await openSigned(item.assets.B03.href);
    const swirTiff = await openSigned(item.assets.B11.href);
    const greenImage = await greenTiff.getImage(), swirImage = await swirTiff.getImage();
    const swirBox = swirImage.getBoundingBox(), swirRes = swirImage.getResolution();
    const greenBox = greenImage.getBoundingBox(), greenRes = greenImage.getResolution();
    const rx = Math.abs(swirRes[0]), ry = Math.abs(swirRes[1]);
    const gx = Math.abs(greenRes[0]), gy = Math.abs(greenRes[1]);
    const swirWindow = [
      Math.max(0, Math.floor((minx - swirBox[0]) / rx)),
      Math.max(0, Math.floor((swirBox[3] - maxy) / ry)),
      Math.min(swirImage.getWidth(), Math.ceil((maxx - swirBox[0]) / rx)),
      Math.min(swirImage.getHeight(), Math.ceil((swirBox[3] - miny) / ry))
    ];
    const greenWindow = [
      Math.max(0, Math.floor((minx - greenBox[0]) / gx)),
      Math.max(0, Math.floor((greenBox[3] - maxy) / gy)),
      Math.min(greenImage.getWidth(), Math.ceil((maxx - greenBox[0]) / gx)),
      Math.min(greenImage.getHeight(), Math.ceil((greenBox[3] - miny) / gy))
    ];
    const width = 160, height = 160;
    const [green] = await greenImage.readRasters({ window: greenWindow, width, height, interleave: false });
    const [swir] = await swirImage.readRasters({ window: swirWindow, width, height, interleave: false });
    const mask = new Uint8Array(width * height);
    const components = [];
    for (let i = 0; i < mask.length; i++) {
      const g = Number(green[i]), s = Number(swir[i]);
      mask[i] = (g > 0 && s > 0 && (g - s) / (g + s) > 0.10) ? 1 : 0;
    }

    // Remove isolated/small components and keep the component nearest the seed point.
    const seen = new Uint8Array(mask.length);
    for (let i = 0; i < mask.length; i++) {
      if (!mask[i] || seen[i]) continue;
      const stack = [i], comp = [];
      seen[i] = 1;
      while (stack.length) {
        const q = stack.pop(); comp.push(q);
        const x = q % width, y = Math.floor(q / width);
        for (const [dx, dy] of [[1,0],[-1,0],[0,1],[0,-1]]) {
          const nx = x + dx, ny = y + dy, n = ny * width + nx;
          if (nx >= 0 && nx < width && ny >= 0 && ny < height && mask[n] && !seen[n]) { seen[n] = 1; stack.push(n); }
        }
      }
      if (comp.length >= 8) components.push(comp);
    }
    const seedX = (c[0] - minx) / (maxx - minx) * width;
    const seedY = (maxy - c[1]) / (maxy - miny) * height;
    let best = null, bestDist = Infinity;
    for (const comp of components) {
      let sx = 0, sy = 0;
      for (const p of comp) { sx += p % width; sy += Math.floor(p / width); }
      sx /= comp.length; sy /= comp.length;
      const d = (sx - seedX) ** 2 + (sy - seedY) ** 2;
      if (d < bestDist) { bestDist = d; best = comp; }
    }
    const selected = new Uint8Array(mask.length);
    if (best) for (const p of best) selected[p] = 1;
    const polygon = tracePolygon(selected, width, height, minx, miny, maxx, maxy, crs);
    if (!polygon) throw new Error("No lake polygon could be isolated at the selected point");
    const area = turf.area(polygon) / 1e6;
    return { polygon, area };
  }

  function tracePolygon(mask, width, height, minx, miny, maxx, maxy, crs) {
    const edges = new Map();
    const key = p => `${p[0]},${p[1]}`;
    function add(a, b) { if (!edges.has(key(a))) edges.set(key(a), []); edges.get(key(a)).push(b); }
    for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
      if (!mask[y * width + x]) continue;
      if (!mask[(y - 1) * width + x]) add([x,y], [x+1,y]);
      if (!mask[y * width + x + 1]) add([x+1,y], [x+1,y+1]);
      if (!mask[(y + 1) * width + x]) add([x+1,y+1], [x,y+1]);
      if (!mask[y * width + x - 1]) add([x,y+1], [x,y]);
    }
    let ring = null;
    for (const [start, outs] of edges) {
      if (!outs.length) continue;
      const parts = start.split(",").map(Number), cur = [parts[0], parts[1]];
      const loop = [cur.slice()], seen = new Set();
      while (true) {
        const nexts = edges.get(key(cur));
        if (!nexts || !nexts.length) break;
        const next = nexts.shift();
        loop.push(next.slice()); cur[0] = next[0]; cur[1] = next[1];
        const id = key(cur); if (id === start) break;
        if (seen.has(id)) break; seen.add(id);
      }
      if (key(cur) === start && loop.length >= 4) { ring = loop; break; }
    }
    if (!ring) return null;
    const toLL = proj4(crs.from, "EPSG:4326");
    const coords = ring.map(p => {
      const x = minx + p[0] / width * (maxx - minx);
      const y = maxy - p[1] / height * (maxy - miny);
      const ll = toLL.forward([x, y]);
      return [ll[0], ll[1]];
    });
    if (key(coords[0]) !== key(coords[coords.length - 1])) coords.push(coords[0]);
    return { type: "Polygon", coordinates: [coords] };
  }

  function download(name, text, type) {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([text], { type }));
    a.download = name;
    a.click();
  }

  async function run() {
    if (!state.point) throw new Error("Select a lake or click the map to choose a point.");
    const fromYear = parseInt(document.querySelector("#live-from").value, 10);\n    const toYear = parseInt(document.querySelector("#live-to").value, 10);\n    if (!Number.isInteger(fromYear) || !Number.isInteger(toYear) || fromYear < 2017 || toYear > new Date().getFullYear() || fromYear > toYear) throw new Error("Choose a valid year range from 2017 through the current year.");\n    const years = Array.from({length: toYear - fromYear + 1}, (_, i) => toYear - i);
    const month = parseInt(document.querySelector("#live-month").value, 10);
    if (!years.length || month < 1 || month > 12) throw new Error("Enter valid years and month.");
    const status = document.querySelector("#live-status"), results = document.querySelector("#live-results");
    status.textContent = "Searching imagery...";
    results.innerHTML = "";
    state.results = [];
    for (const year of years) {
      status.textContent = `Extracting ${year}-${String(month).padStart(2,"0")}...`;
      const item = await stacItem(year, month, state.point);
      const result = await extractOne(item, state.point);
      state.results.push({ year, month, area: result.area, polygon: result.polygon, item: item.id });
    }
    for (const layer of state.polygonLayers) window.__lakeApp.map.removeLayer(layer);
    state.polygonLayers = [];
    for (const r of state.results) {
      const feature = { type:"Feature", properties:{year:r.year,month:r.month}, geometry:r.polygon };
      const layer = L.geoJSON(feature, { style:{color:"#ff7800",weight:2,fillOpacity:.25} }).addTo(window.__lakeApp.map);
      layer.bindTooltip(`${r.year}-${String(r.month).padStart(2,"0")}: ${r.area.toFixed(4)} km²`);
      state.polygonLayers.push(layer);
    }
    if (state.polygonLayers.length) {
      const group = L.featureGroup(state.polygonLayers);
      window.__lakeApp.map.fitBounds(group.getBounds(), { padding:[20,20], maxZoom:13 });
    }
    const sorted = [...state.results].sort((a,b) => a.year-b.year);
    for (let i = 0; i < sorted.length; i++) {
      if (!i) { sorted[i].gained = 0; sorted[i].lost = 0; continue; }
      const previous = { type:"Feature", properties:{}, geometry:sorted[i-1].polygon };
      const current = { type:"Feature", properties:{}, geometry:sorted[i].polygon };
      const gained = turf.difference(turf.featureCollection([current, previous]));
      const lost = turf.difference(turf.featureCollection([previous, current]));
      sorted[i].gained = gained ? turf.area(gained)/1e6 : 0;
      sorted[i].lost = lost ? turf.area(lost)/1e6 : 0;
    }
    results.innerHTML = sorted.map((r,i) => {
      const prev = i ? sorted[i-1].area : null;
      const pct = prev ? (r.area-prev)/prev*100 : null;
      return `<div class="row"><span>${r.year}-${String(r.month).padStart(2,"0")}</span><span>${r.area.toFixed(4)} km²${pct === null ? "" : ` · ${pct >= 0 ? "+" : ""}${pct.toFixed(1)}% vs prior year · gained ${r.gained.toFixed(4)} · lost ${r.lost.toFixed(4)} km²`}</span></div>`;
    }).join("");
    document.querySelector("#live-geojson").disabled = false;
    document.querySelector("#live-csv").disabled = false;\n    document.querySelector("#live-shp").disabled = false;
    status.textContent = "Extraction complete. Validate polygons against the satellite image; MNDWI can include shadows, ice and turbid water.";
  }

  function init() {
    injectUI();
    const app = window.__lakeApp;
    app.map.on("click", e => setPoint(e.latlng.lat, e.latlng.lng, "Map point"));
    document.addEventListener("click", e => {
      if (!e.target.closest(".row[data-id]")) return;
      const id = e.target.closest(".row[data-id]").dataset.id;
      const lake = lakePointFromId(id);
      if (lake) setPoint(lake.lat, lake.lon, lake.name || lake.id);
    });
    document.querySelector("#live-run").onclick = () => run().catch(e => { document.querySelector("#live-status").textContent = e.message; });
    document.querySelector("#live-geojson").onclick = () => {
      const features = state.results.map(r => ({ type:"Feature", properties:{year:r.year,month:r.month,area_km2:r.area,water_gained_km2:r.gained||0,water_lost_km2:r.lost||0,scene:r.item}, geometry:r.polygon }));
      download("lake-extractions.geojson", JSON.stringify({type:"FeatureCollection",features}, null, 2), "application/geo+json");
    };
    document.querySelector("#live-shp").onclick = async () => {\n      try {\n        if (!window.shpwrite) throw new Error("Shapefile export library did not load. Refresh and try again.");\n        const features = state.results.map(r => ({ type:"Feature", properties:{year:r.year,month:r.month,area_km2:Number(r.area.toFixed(6)),gained_km2:Number((r.gained||0).toFixed(6)),lost_km2:Number((r.lost||0).toFixed(6)),scene:String(r.item).slice(0,80)}, geometry:r.polygon }));\n        const archive = await window.shpwrite.zip({type:"FeatureCollection",features}, {folder:"lake-extractions",types:{polygon:"lake_polygons"}});\n        const url = URL.createObjectURL(archive); const a = document.createElement("a"); a.href=url; a.download="lake-extractions-shapefile.zip"; a.click(); setTimeout(()=>URL.revokeObjectURL(url),1500);\n      } catch (e) { document.querySelector("#live-status").textContent = "Shapefile export failed: " + e.message; }\n    };\n    document.querySelector("#live-csv").onclick = () => {
      const sorted = [...state.results].sort((a,b)=>a.year-b.year);
      const rows = [["year","month","area_km2","percent_change_vs_previous_year","water_gained_km2","water_lost_km2"]];
      sorted.forEach((r,i) => {
        const prev = i ? sorted[i-1] : null;
        const pct = prev ? (r.area-prev.area)/prev.area*100 : "";
        rows.push([r.year,r.month,r.area.toFixed(6),pct === "" ? "" : pct.toFixed(3),(r.gained||0).toFixed(6),(r.lost||0).toFixed(6)]);
      });
      download("lake-extractions.csv", rows.map(r => r.join(",")).join("\n"), "text/csv");
    };
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
