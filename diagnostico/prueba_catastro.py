"""Prueba: m² de los competidores cerca de Bravo Murillo 107 según el Catastro (datos no protegidos)."""
import re
import sys
import time
import xml.etree.ElementTree as ET

import geopandas as gpd
import pandas as pd
import requests

BASE = "https://ovc.catastro.meh.es/ovcservweb/OVCSWLocalizacionRC"
H = {"User-Agent": "estudios-demanda-centros-deportivos/0.1"}
LON, LAT = -3.704515, 40.448058


def xml(url, params):
    for i in range(4):
        try:
            r = requests.get(url, params=params, headers=H, timeout=30)
            r.raise_for_status()
            t = re.sub(r'\sxmlns="[^"]+"', "", r.text, count=0)
            return ET.fromstring(t.encode("utf-8"))
        except Exception as e:  # noqa: BLE001
            err = e
            time.sleep(3 * (i + 1))
    raise err


def txt(n, path):
    x = n.find(path)
    return (x.text or "").strip() if x is not None and x.text else ""


def parcelas_cerca(lon, lat):
    r = xml(f"{BASE}/OVCCoordenadas.asmx/Consulta_RCCOOR_Distancia",
            {"SRS": "EPSG:4326", "Coordenada_X": lon, "Coordenada_Y": lat})
    salida = []
    for c in r.iter("pcd"):
        rc = txt(c, "geo/pc/pc1") + txt(c, "geo/pc/pc2") or txt(c, "pc/pc1") + txt(c, "pc/pc2")
        salida.append((rc, float(txt(c, "dis") or 0), txt(c, "ldt")))
    if not salida:
        r = xml(f"{BASE}/OVCCoordenadas.asmx/Consulta_RCCOOR", {"SRS": "EPSG:4326", "Coordenada_X": lon, "Coordenada_Y": lat})
        for c in r.iter("coord"):
            salida.append((txt(c, "pc/pc1") + txt(c, "pc/pc2"), 0.0, txt(c, "ldt")))
    return sorted(salida, key=lambda x: x[1])


def detalle(rc20):
    """Uso, m² y construcciones de un inmueble (referencia de 20 caracteres)."""
    r = xml(f"{BASE}/OVCCallejero.asmx/Consulta_DNPRC", {"Provincia": "", "Municipio": "", "RC": rc20})
    b = r.find(".//bico")
    if b is None:
        return {}
    bi = b.find("bi")
    partes = [f"{txt(c, 'lcd')} {txt(c, 'dfcons/stl')} m² pl.{txt(c, 'dt/lourb/loint/pt')}" for c in b.iter("cons")]
    return {"uso": txt(bi, "debi/luso"), "m2": float(txt(bi, "debi/sfc") or 0), "anyo": txt(bi, "debi/ant"),
            "construcciones": "; ".join(partes)}


BAJAS = re.compile(r"^(-\d+|00|EN|OD|UE|BJ|SM|SS|PB|LO)$")
MAX_CONSULTAS = 45


def inmuebles(rc14):
    r = xml(f"{BASE}/OVCCallejero.asmx/Consulta_DNPRC", {"Provincia": "", "Municipio": "", "RC": rc14})
    salida = []
    for n in r.iter("rcdnp"):
        rc = "".join(txt(n, f"rc/{k}") for k in ("pc1", "pc2", "car", "cc1", "cc2"))
        salida.append({"rc": rc, "uso": txt(n, "debi/luso"), "m2": float(txt(n, "debi/sfc") or 0),
                       "planta": txt(n, "dt/locs/lous/lourb/loint/pt"), "puerta": txt(n, "dt/locs/lous/lourb/loint/pu"),
                       "anyo": txt(n, "debi/ant")})
    for b in r.iter("bico"):  # la parcela tiene un único inmueble
        bi = b.find("bi")
        rc = "".join(txt(bi, f"idbi/rc/{k}") for k in ("pc1", "pc2", "car", "cc1", "cc2"))
        partes = [f"{txt(c, 'lcd')} {txt(c, 'dfcons/stl')} m² (pl. {txt(c, 'dt/lourb/loint/pt')})" for c in b.iter("cons")]
        salida.append({"rc": rc, "uso": txt(bi, "debi/luso"), "m2": float(txt(bi, "debi/sfc") or 0),
                       "planta": "", "puerta": "", "anyo": txt(bi, "debi/ant"), "construcciones": "; ".join(partes)})
    if not salida:
        err = txt(r, "lerr/err/des")
        if err:
            raise RuntimeError(err)
    # La lista de la parcela no trae uso ni m²: se consulta cada inmueble, primero los de planta baja y sótanos
    sin_dato = [u for u in salida if not u["uso"]]
    orden = sorted(sin_dato, key=lambda u: (not BAJAS.match(u["planta"] or ""), u["planta"]))
    for u in orden[:MAX_CONSULTAS]:
        try:
            u.update(detalle(u["rc"]))
        except Exception as e:  # noqa: BLE001
            u["uso"] = f"error {e}"
        time.sleep(0.3)
    return [u for u in salida if u["uso"]] + [{**u, "uso": "(no consultado)"} for u in orden[MAX_CONSULTAS:]]


NO_LOCAL = ("residencial", "almac", "estacionamiento", "suelo sin", "no consultado", "error")


def clasificar(units):
    if not units:
        return "Sin datos", None, []
    nores = [u for u in units if not any(p in u["uso"].lower() for p in NO_LOCAL)]
    dep = [u for u in nores if "deport" in u["uso"].lower()]
    if len(units) == 1 and nores:
        return "Edificio entero", units[0], nores
    if dep:
        return "Uso deportivo", max(dep, key=lambda u: u["m2"]), nores
    if len(nores) == 1:
        return "Único local no residencial", nores[0], nores
    if nores:
        return "Varios candidatos (revisar)", max(nores, key=lambda u: u["m2"]), nores
    return "Solo viviendas/garajes", None, []


comp = gpd.read_parquet("datos/competidores.parquet")
c = gpd.GeoSeries.from_xy([LON], [LAT], crs=4326).to_crs(3035).iloc[0]
m = comp.to_crs(3035)
m["dist"] = m.distance(c).round(0)
sel = m[(m["dist"] < 1100) & m["tipo"].isin(["Gimnasio", "Centro deportivo", "Piscina"])].sort_values("dist")
# Variedad: todas las cadenas conocidas cercanas y el resto por cercanía
sys.path.insert(0, "procesar")
cad = sel[sel["nombre"].str.contains("vivagym|viva gym|basic|altafit|anytime|go fit|forus|synergym|fitness park|dreamfit", case=False)]
sel = pd.concat([cad, sel.drop(cad.index)]).head(22).sort_values("dist")

filas = []
for _, f in sel.iterrows():
    lon, lat = comp.loc[f.name].geometry.x, comp.loc[f.name].geometry.y
    try:
        parcelas = parcelas_cerca(lon, lat)
        rc14, d, ldt = parcelas[0] if parcelas else ("", None, "")
        units = inmuebles(rc14) if rc14 else []
        caso, elegido, nores = clasificar(units)
        filas.append({
            "Competidor": f["nombre"], "Tipo": f["tipo"], "Fuente": f.get("fuente", ""), "Dir. competidor": f["calle"],
            "Dist. (m)": int(f["dist"]), "Parcela": rc14, "Dist. parcela (m)": d, "Dirección Catastro": ldt,
            "Inmuebles": len(units), "No residenciales": len(nores), "Caso": caso,
            "Uso elegido": elegido["uso"] if elegido else "", "m² elegido": elegido["m2"] if elegido else None,
            "Planta": elegido["planta"] if elegido else "", "Año": elegido["anyo"] if elegido else "",
            "Candidatos": "; ".join(f"{u['uso']} {u['m2']:.0f} m² pl.{u['planta']}" for u in nores[:10]),
            "Usos": "; ".join(f"{k} {v}" for k, v in pd.Series([u["uso"] for u in units]).value_counts().items()),
            "Construcciones": elegido.get("construcciones", "") if elegido else "",
        })
    except Exception as e:  # noqa: BLE001
        filas.append({"Competidor": f["nombre"], "Tipo": f["tipo"], "Caso": f"Error: {e}"})
    time.sleep(1)

df = pd.DataFrame(filas)
df.to_csv("prueba_catastro.csv", index=False)
pd.set_option("display.width", 400); pd.set_option("display.max_colwidth", 120); pd.set_option("display.max_columns", 30)
print(df.to_string())
print(df["Caso"].value_counts())
