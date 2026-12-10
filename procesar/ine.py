"""Descarga de datos del INE: contornos de secciones censales y Atlas de Renta (ADRH)."""
from __future__ import annotations

import io
import re

import geopandas as gpd
import pandas as pd
import requests  # noqa: F401

import red  # mismo módulo que usa la app (TLS + reintentos)

HEADERS = {"User-Agent": "estudios-demanda-centros-deportivos/0.1"}

# --- Contornos de secciones censales (OGC API Features del INE) -------------
OGC_BASE = "https://www.ine.es/geoserver/ogc/features/v1"

# --- Atlas de Distribución de Renta de los Hogares ---------------------------
ADRH_OPERACION = 353
TABLAS_URL = "https://servicios.ine.es/wstempus/js/ES/TABLAS_OPERACION/{op}"
CSV_URL = "https://www.ine.es/jaxiT3/files/t/csv_bdsc/{id}.csv"

INDICADORES = {
    # columna de salida: texto que identifica el indicador en el INE
    "renta_persona": "renta neta media por persona",
    "renta_hogar": "renta neta media por hogar",
    "poblacion": "población",
    "edad_media": "edad media",
    "pct_menor_18": "menor de 18",
    "pct_65_mas": "65 y más",
    "tamano_hogar": "tamaño medio del hogar",
    "pct_unipersonal": "hogares unipersonales",
}

RE_SECCION = re.compile(r"^\d{10}$")


# ============================================================================
# Contornos
# ============================================================================
def listar_colecciones() -> list[dict]:
    r = red.get(f"{OGC_BASE}/collections", params={"f": "json"}, headers=HEADERS, timeout=60)
    r.raise_for_status()
    return [{"id": c["id"], "titulo": c.get("title", c["id"])} for c in r.json()["collections"]]


def elegir_coleccion(colecciones: list[dict], anyo_preferido: int | None = None) -> str:
    """Elige la capa de secciones del año más adecuado (el del padrón de los datos de renta)."""
    candidatas = []
    for c in colecciones:
        texto = f"{c['id']} {c['titulo']}"
        if "Censo_Poblacion" in texto:  # capas históricas de los censos 2001/2011
            continue
        anyos = [int(a) for a in re.findall(r"(20\d{2})", texto)]
        candidatas.append((anyos[0] if anyos else 0, c["id"]))
    if not candidatas:
        raise RuntimeError("No se encontró ninguna capa de secciones censales en el INE.")
    if anyo_preferido:
        exactas = [c for c in candidatas if c[0] == anyo_preferido]
        if exactas:
            return exactas[0][1]
    return max(candidatas)[1]


def _codigo_seccion(gdf: gpd.GeoDataFrame) -> pd.Series:
    """Encuentra (o construye) el código de sección de 10 dígitos."""
    if {"CUMUN", "CDIS", "CSEC"}.issubset(gdf.columns):
        return gdf["CUMUN"].astype(str).str.zfill(5) + gdf["CDIS"].astype(str).str.zfill(2) + gdf["CSEC"].astype(str).str.zfill(3)
    for col in gdf.columns:
        if col == "geometry":
            continue
        valores = gdf[col].astype(str).str.extract(r"(\d{10})")[0]
        if valores.notna().mean() > 0.9:
            return valores
    raise RuntimeError(f"No se encuentra el código de sección en las columnas: {list(gdf.columns)}")


def secciones_en_bbox(coleccion: str, bbox: tuple[float, float, float, float] | None = None, progreso=None,
                      limite: int = 1000, vacio_ok: bool = False) -> gpd.GeoDataFrame:
    """Descarga las secciones censales que tocan un rectángulo (lon/lat); sin rectángulo, todas."""
    url = f"{OGC_BASE}/collections/{coleccion}/items"
    params = {"limit": limite, "f": "application/geo+json"}
    if bbox is not None:
        params["bbox"] = ",".join(f"{v:.6f}" for v in bbox)
    features = []
    while url:
        r = red.get(url, params=params, headers=HEADERS, timeout=120)
        r.raise_for_status()
        datos = r.json()
        features += datos.get("features", [])
        if progreso:
            progreso(len(features))
        url = next((l["href"] for l in datos.get("links", []) if l.get("rel") == "next"), None)
        params = None  # el enlace "next" ya lleva los parámetros
    if not features:
        if vacio_ok:
            return gpd.GeoDataFrame({"seccion": []}, geometry=[], crs="EPSG:4326")
        raise RuntimeError("El INE no devolvió secciones censales para esta zona.")
    gdf = gpd.GeoDataFrame.from_features(features, crs="EPSG:4326")
    # La capa del INE mezcla secciones (TIPO "SECCIONADO") con polígonos de distrito completos
    # (TIPO "DISTRITO", código de sección "000") que se solapan con ellas: solo queremos secciones.
    if "TIPO" in gdf.columns:
        gdf = gdf[gdf["TIPO"].astype(str).str.upper() != "DISTRITO"]
    if gdf.empty:
        if vacio_ok:
            return gpd.GeoDataFrame({"seccion": []}, geometry=[], crs="EPSG:4326")
        raise RuntimeError("El INE no devolvió secciones censales para esta zona.")
    gdf["seccion"] = _codigo_seccion(gdf)
    gdf = gdf[~gdf["seccion"].astype(str).str.endswith("000")]
    return gdf[["seccion", "geometry"]].dropna(subset=["seccion"])


# ============================================================================
# Atlas de renta (ADRH)
# ============================================================================
def tablas_adrh() -> pd.DataFrame:
    """Tablas de la operación ADRH a nivel de sección censal (una por provincia y tipo)."""
    r = red.get(TABLAS_URL.format(op=ADRH_OPERACION), headers=HEADERS, timeout=60)
    r.raise_for_status()
    df = pd.DataFrame(r.json())
    df = df[df["Codigo"].astype(str).str.contains("SECC", na=False)]

    def tipo(nombre: str) -> str | None:
        n = nombre.lower()
        if "renta media y mediana" in n:
            return "renta"
        if "demogr" in n:
            return "demografia"
        return None

    df["tipo"] = df["Nombre"].map(tipo)
    return df.dropna(subset=["tipo"])[["Id", "Nombre", "tipo"]]


def provincia_de_tabla(tabla_id: int) -> str | None:
    """Lee solo las primeras líneas del CSV para saber a qué provincia corresponde."""
    with red.get(CSV_URL.format(id=tabla_id), headers=HEADERS, timeout=60, stream=True) as r:
        r.raise_for_status()
        for i, linea in enumerate(r.iter_lines()):
            m = re.search(rb"(?<!\d)(\d{5})(?!\d)", linea)
            if i > 0 and m:
                return m.group(1).decode()[:2]
            if i > 20:
                break
    return None


def _leer_csv_ine(contenido: bytes) -> pd.DataFrame:
    for codificacion in ("utf-8-sig", "latin-1"):
        try:
            return pd.read_csv(io.BytesIO(contenido), sep=";", dtype=str, encoding=codificacion)
        except UnicodeDecodeError:
            continue
    raise RuntimeError("No se pudo leer el CSV del INE.")


def _a_numero(serie: pd.Series) -> pd.Series:
    limpio = serie.astype(str).str.strip().str.replace(".", "", regex=False).str.replace(",", ".", regex=False)
    return pd.to_numeric(limpio, errors="coerce")


def parsear_adrh(df: pd.DataFrame) -> pd.DataFrame:
    """Convierte una tabla ADRH (formato largo) en una fila por sección y una columna por indicador.

    Se queda con el último año disponible. Devuelve también la columna 'anyo'.
    """
    col_secc = next(c for c in df.columns if "secci" in c.lower())
    col_valor = df.columns[-1]
    col_periodo = next(c for c in df.columns if "periodo" in c.lower())
    col_ind = [c for c in df.columns if c not in (col_secc, col_valor, col_periodo)][-1]

    df = df.copy()
    df["seccion"] = df[col_secc].astype(str).str.extract(r"^(\d{10})")[0]
    df = df.dropna(subset=["seccion"])
    df["anyo"] = pd.to_numeric(df[col_periodo], errors="coerce")
    df["valor"] = _a_numero(df[col_valor])

    salida, anyos = [], {}
    for nombre, patron in INDICADORES.items():
        if nombre == "poblacion":
            mascara = df[col_ind].str.strip().str.lower() == "población"
        else:
            mascara = df[col_ind].str.lower().str.contains(patron, regex=False)
        sub = df[mascara]
        if sub.empty:
            continue
        ultimo = sub["anyo"].max()
        anyos[nombre] = int(ultimo)
        serie = sub[sub["anyo"] == ultimo].groupby("seccion")["valor"].first().rename(nombre)
        salida.append(serie)

    if not salida:
        return pd.DataFrame(columns=["seccion"])
    res = pd.concat(salida, axis=1)
    res.index.name = "seccion"
    res = res.reset_index()
    res.attrs["anyos"] = anyos
    return res


def descargar_adrh(tabla_id: int) -> pd.DataFrame:
    r = red.get(CSV_URL.format(id=tabla_id), headers=HEADERS, timeout=300)
    r.raise_for_status()
    return parsear_adrh(_leer_csv_ine(r.content))
