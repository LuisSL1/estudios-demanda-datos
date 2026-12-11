"""Prueba del módulo catastro.py de la app con competidores cerca de Bravo Murillo 107."""
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import geopandas as gpd
import pandas as pd

sys.path.insert(0, "diagnostico")
import catastro  # noqa: E402

LON, LAT = -3.704515, 40.448058
comp = gpd.read_parquet("datos/competidores.parquet")
import re as _re
CAD = "viva ?gym|basic ?fit|synergym|planet fitness|fitness park|anytime|alta ?fit|dream ?fit|metropolitan|david lloyd|viding|go ?fit|forus|supera"
comp.loc[comp["nombre"].str.lower().str.contains(CAD, regex=True), "tipo"] = "Cadena"
c = gpd.GeoSeries.from_xy([LON], [LAT], crs=4326).to_crs(3035).iloc[0]
m = comp.to_crs(3035)
m["dist"] = m.distance(c).round(0)
sel = m[(m["dist"] < 1000) & m["tipo"].isin(["Gimnasio", "Centro deportivo", "Cadena"])].sort_values("dist").head(40)


def una(idx):
    f = comp.loc[idx]
    direccion = " ".join(x for x in (f["calle"], f["numero"]) if x)
    t = time.time()
    r = catastro.estimar(f.geometry.x, f.geometry.y, direccion)
    return {"Competidor": f["nombre"], "Dirección": direccion, "Parcela": r.get("parcela", ""), "Fiabilidad": r["fiabilidad"],
            "m²": r.get("m2"), "Uso": r.get("uso", ""), "Motivo": r.get("motivo", ""), "Candidatos": r.get("candidatos", ""),
            "Construcciones": r.get("construcciones", ""), "s": round(time.time() - t, 1)}


t0 = time.time()
with ThreadPoolExecutor(max_workers=2) as ex:
    filas = list(ex.map(una, sel.index))
df = pd.DataFrame(filas)
df.to_csv("prueba_catastro.csv", index=False)
pd.set_option("display.width", 400); pd.set_option("display.max_colwidth", 100); pd.set_option("display.max_columns", 30)
print(df.drop(columns=["Construcciones", "Candidatos"]).to_string())
print(df["Fiabilidad"].value_counts(), "total", round(time.time() - t0), "s; media", df["s"].mean())
