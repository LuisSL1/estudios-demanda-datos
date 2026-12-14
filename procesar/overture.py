"""Segunda fuente de competencia: lugares de Overture Maps (abiertos, sin datos de OpenStreetMap).

Uso (en GitHub Actions):
    python procesar/overture.py descargar SALIDA.parquet      # último release, solo deporte en España

Después, procesar/competencia.py cruza estos lugares con los de OpenStreetMap (`cruzar`):
- si un lugar de Overture coincide con uno de OpenStreetMap (cerca y con nombre parecido), el
  competidor queda como «Ambas» y se completan con Overture la dirección, la web y el teléfono que falten;
- los que solo están en Overture se añaden como competidores nuevos («Overture»).

Licencias: Overture places se publica con CDLA Permissive 2.0 / Apache 2.0 / CC0 según la fuente.
"""
from __future__ import annotations

import difflib
import re
import subprocess
import sys

import geopandas as gpd
import numpy as np
import pandas as pd

from competencia import normalizar

S3 = "s3://overturemaps-us-west-2/release"

# Categoría de Overture (taxonomy.primary) → tipo de competidor
TIPO_CATEGORIA = {
    "gym": "Gimnasio", "boxing_gym": "Gimnasio", "boot_camp": "Gimnasio", "aerial_fitness_center": "Gimnasio",
    "cycle_studio": "Gimnasio", "cycling_class": "Gimnasio", "gymnastics_center": "Gimnasio",
    "yoga_studio": "Estudio", "pilates_studio": "Estudio", "dance_studio": "Estudio", "tai_chi_studio": "Estudio",
    "boxing_class": "Estudio", "martial_arts_club": "Estudio", "chinese_martial_arts_club": "Estudio",
    "karate_club": "Estudio", "taekwondo_club": "Estudio", "self_defense_class": "Estudio",
    "sports_complex": "Centro deportivo", "sport_or_fitness_facility": "Centro deportivo",
    "sport_or_recreation_club": "Centro deportivo", "paddle_tennis_club": "Centro deportivo",
    "tennis_court": "Centro deportivo", "squash_court": "Centro deportivo", "racquetball_court": "Centro deportivo",
    "rock_climbing_gym": "Centro deportivo", "badminton_court": "Centro deportivo", "fencing_club": "Centro deportivo",
    "gymnastics_club": "Centro deportivo",
    "swimming_pool": "Piscina",
}
# Nombres que no son instalaciones deportivas (empresas de obras, clínicas, tiendas…)
NO_INSTALACION = re.compile(r"construcci|reforma|mantenimiento|fisioterap|cl[ií]nica|tienda|store|shop|distribu|personal trainer|entrenador personal|"
                            r"^druni\b|perfumer|sociosanitari|autoescuela",
                            re.IGNORECASE)
GENERICAS = {"sport_or_fitness_facility", "sport_or_recreation_club"}  # categorías vagas: se exige más confianza
CONFIANZA_MIN = 0.5
CONFIANZA_MIN_GENERICAS = 0.7

SERVICIO_CATEGORIA = {
    "gym": "Sala fitness", "boxing_gym": "Sala fitness", "aerial_fitness_center": "Sala fitness", "gymnastics_center": "Sala fitness",
    "boot_camp": "Crossfit",
    "yoga_studio": "Salas de actividades", "pilates_studio": "Salas de actividades", "dance_studio": "Salas de actividades",
    "tai_chi_studio": "Salas de actividades", "boxing_class": "Salas de actividades", "martial_arts_club": "Salas de actividades",
    "chinese_martial_arts_club": "Salas de actividades", "karate_club": "Salas de actividades",
    "taekwondo_club": "Salas de actividades", "self_defense_class": "Salas de actividades",
    "cycle_studio": "Salas de actividades", "cycling_class": "Salas de actividades",
    "swimming_pool": "Piscina", "paddle_tennis_club": "Pistas de pádel", "tennis_court": "Pistas de tenis",
    "squash_court": "Squash", "racquetball_court": "Squash", "rock_climbing_gym": "Escalada", "badminton_court": "Bádminton",
    "soccer_field": "Campo de fútbol", "futsal_field": "Fútbol sala", "basketball_court": "Baloncesto", "spa": "Spa / sauna",
}
SERVICIO_NOMBRE = [  # palabras en el nombre → servicio
    (r"p[aá]del", "Pistas de pádel"), (r"crossfit|cross fit", "Crossfit"), (r"piscina|nataci[oó]n|swim|aqua", "Piscina"),
    (r"\bspa\b|wellness|sauna", "Spa / sauna"), (r"yoga|pilates|danza|dance|baile|zumba|ballet|karate|judo|taekwondo|aikido|"
                                                   r"boxeo|boxing|kick|muay|jiu|krav|artes marciales|kung", "Salas de actividades"),
    (r"tenis\b|tennis", "Pistas de tenis"), (r"escalada|climb|boulder|rocódromo", "Escalada"),
]

# Palabras que no distinguen un gimnasio de otro al comparar nombres
GENERICOS = set("""gimnasio gimnasios gym gyms club clubs centro center centre deportivo deportiva deportivos deporte deportes sport sports
fitness fit studio estudio escuela school academia academy de del la las el los y and the en madrid barcelona valencia sevilla
cd c d sl s l sa sociedad asociacion asociación instalaciones instalacion municipal polideportivo box crossfit yoga pilates""".split())


def ultimo_release() -> str:
    salida = subprocess.run(["aws", "s3", "ls", "--no-sign-request", f"{S3}/"], capture_output=True, text=True, check=True).stdout
    return max(re.findall(r"(\d{4}-\d{2}-\d{2}\.\d+)/", salida))


def descargar(destino: str, release: str | None = None) -> str:
    """Lugares deportivos de Overture en España → parquet (columnas planas)."""
    import duckdb
    release = release or ultimo_release()
    con = duckdb.connect()
    con.sql("INSTALL httpfs; LOAD httpfs; INSTALL spatial; LOAD spatial; SET s3_region='us-west-2';")
    cats = ", ".join(f"'{c}'" for c in TIPO_CATEGORIA)
    con.sql(f"""
        COPY (
          SELECT id, names.primary AS nombre, taxonomy.primary AS categoria,
                 array_to_string(coalesce(taxonomy.alternates, []), ';') AS alternativas,
                 confidence AS confianza, operating_status AS estado,
                 websites[1] AS web, phones[1] AS telefono,
                 addresses[1].freeform AS direccion, addresses[1].postcode AS cp, addresses[1].locality AS municipio,
                 brand.names.primary AS marca, sources[1].dataset AS origen,
                 ST_X(geometry) AS lon, ST_Y(geometry) AS lat
          FROM read_parquet('{S3}/{release}/theme=places/type=place/*', hive_partitioning=1)
          WHERE ((bbox.xmin BETWEEN -9.6 AND 4.5 AND bbox.ymin BETWEEN 35.1 AND 44.0)
              OR (bbox.xmin BETWEEN -18.3 AND -13.2 AND bbox.ymin BETWEEN 27.5 AND 29.6))
            AND addresses[1].country = 'ES'
            AND taxonomy.primary IN ({cats})
        ) TO '{destino}' (FORMAT parquet, COMPRESSION zstd)""")
    return release


def servicios_overture(categoria: str, alternativas: str, nombre: str) -> set[str]:
    s = set()
    for c in [categoria] + [a for a in (alternativas or "").split(";") if a]:
        if c in SERVICIO_CATEGORIA:
            s.add(SERVICIO_CATEGORIA[c])
    n = (nombre or "").lower()
    for patron, servicio in SERVICIO_NOMBRE:
        if re.search(patron, n):
            s.add(servicio)
    return s


def preparar(df: pd.DataFrame) -> gpd.GeoDataFrame:
    """Filtra (abiertos, con nombre y confianza suficiente), tipifica y quita duplicados internos."""
    df = df.copy()
    df = df[df["nombre"].fillna("").str.strip() != ""]
    df = df[df["estado"].fillna("") != "permanently_closed"]
    df = df[~df["nombre"].str.contains(NO_INSTALACION)]
    minimo = np.where(df["categoria"].isin(GENERICAS), CONFIANZA_MIN_GENERICAS, CONFIANZA_MIN)
    df = df[df["confianza"].fillna(0) >= minimo]
    df["tipo"] = df["categoria"].map(TIPO_CATEGORIA)
    df = df[df["tipo"].notna()]
    df["servicios_set"] = [servicios_overture(c, a, n) for c, a, n in zip(df["categoria"], df["alternativas"], df["nombre"])]
    gdf = gpd.GeoDataFrame(df, geometry=gpd.points_from_xy(df["lon"], df["lat"]), crs=4326).reset_index(drop=True)

    # Duplicados dentro de Overture (p. ej. el mismo gimnasio desde Meta y desde Microsoft): mismo nombre
    # normalizado a menos de 100 m. Se queda el de mayor confianza y se juntan servicios y datos.
    gdf["nombre_norm"] = gdf["nombre"].map(normalizar)
    gdf = gdf.sort_values("confianza", ascending=False).reset_index(drop=True)
    m = gdf.to_crs(3035)
    pares = gpd.sjoin(gpd.GeoDataFrame({"a": m.index, "na": m["nombre_norm"]}, geometry=m.geometry, crs=3035),
                      gpd.GeoDataFrame({"b": m.index, "nb": m["nombre_norm"]}, geometry=m.geometry, crs=3035),
                      predicate="dwithin", distance=100)
    pares = pares[(pares["a"] < pares["b"]) & (pares["na"] == pares["nb"])][["a", "b"]]
    # …o mismo nombre y misma dirección aunque las coordenadas estén lejos (pasa en algunos registros de Meta)
    gdf["dir_norm"] = gdf["direccion"].fillna("").map(normalizar)
    con_dir = gdf[gdf["dir_norm"] != ""].reset_index()
    misma_dir = con_dir.merge(con_dir, on=["nombre_norm", "dir_norm"])
    misma_dir = misma_dir[misma_dir["index_x"] < misma_dir["index_y"]].rename(columns={"index_x": "a", "index_y": "b"})[["a", "b"]]
    pares = pd.concat([pares, misma_dir]).drop_duplicates()
    quitar = set()
    for a, b in zip(pares["a"], pares["b"]):
        if a in quitar or b in quitar:
            continue
        gdf.at[a, "servicios_set"] = gdf.at[a, "servicios_set"] | gdf.at[b, "servicios_set"]
        for c in ("web", "telefono", "direccion", "cp", "municipio"):
            if pd.isna(gdf.at[a, c]) and not pd.isna(gdf.at[b, c]):
                gdf.at[a, c] = gdf.at[b, c]
        quitar.add(b)
    return gdf.drop(index=list(quitar)).drop(columns="dir_norm").reset_index(drop=True)


def _significativos(nombre_norm: str) -> set[str]:
    return {t for t in nombre_norm.split() if t not in GENERICOS and len(t) > 2}


def parecidos(a: str, b: str) -> bool:
    """¿Dos nombres (normalizados) son del mismo sitio? Comparte una palabra distintiva o se parecen mucho."""
    if not a or not b:
        return False
    if a == b or a in b or b in a:
        return True
    sa, sb = _significativos(a), _significativos(b)
    if sa & sb:
        return True
    # Se compara lo distintivo (sin «gimnasio», «club», «fitness»…), para no unir «Gimnasio Sol» con «Gimnasio Luna»
    ra = " ".join(t for t in a.split() if t not in GENERICOS) or a
    rb = " ".join(t for t in b.split() if t not in GENERICOS) or b
    return difflib.SequenceMatcher(None, ra.replace(" ", ""), rb.replace(" ", "")).ratio() >= 0.8


DISTANCIA_CRUCE_M = 150          # nombres parecidos
DISTANCIA_MISMO_NOMBRE_M = 400   # nombre idéntico (las coordenadas de una y otra fuente a veces difieren bastante)
DISTANCIA_SIN_NOMBRE_M = 50


def cruzar(osm: gpd.GeoDataFrame, ov: gpd.GeoDataFrame) -> tuple[gpd.GeoDataFrame, dict]:
    """Une los competidores de OpenStreetMap (salida de competencia.procesar) con los de Overture (preparar).

    Devuelve el conjunto final con las columnas id, fuente («Ambas», «OpenStreetMap», «Overture»),
    overture_id y confianza, y un resumen con los recuentos.
    """
    from competencia import ordenar

    osm = osm.copy().reset_index(drop=True)
    osm["id"] = osm["osm_id"]
    osm["fuente"] = "OpenStreetMap"
    osm["overture_id"] = ""
    osm["confianza"] = np.nan
    osm["nombre_norm"] = osm["nombre"].map(normalizar)
    servicios = [set(s.split(", ")) - {""} for s in osm["servicios"]]

    o3 = osm.to_crs(3035)
    v3 = ov.to_crs(3035)
    cerca = gpd.sjoin(gpd.GeoDataFrame({"io": o3.index}, geometry=o3.geometry, crs=3035),
                      gpd.GeoDataFrame({"iv": v3.index}, geometry=v3.geometry, crs=3035),
                      predicate="dwithin", distance=DISTANCIA_MISMO_NOMBRE_M)
    cerca["dist"] = [o3.geometry.iloc[i].distance(v3.geometry.iloc[j]) for i, j in zip(cerca["io"], cerca["iv"])]
    cerca = cerca.sort_values("dist")

    usados_ov = set()
    for io, iv, d in zip(cerca["io"], cerca["iv"], cerca["dist"]):
        if iv in usados_ov:
            continue
        n_osm, n_ov = osm.at[io, "nombre_norm"], ov.at[iv, "nombre_norm"]
        sin_nombre = not n_osm and d <= DISTANCIA_SIN_NOMBRE_M
        if not ((n_osm and n_osm == n_ov) or (d <= DISTANCIA_CRUCE_M and parecidos(n_osm, n_ov)) or sin_nombre):
            continue
        usados_ov.add(iv)
        f = ov.loc[iv]
        osm.at[io, "fuente"] = "Ambas"
        if not osm.at[io, "overture_id"]:
            osm.at[io, "overture_id"] = f["id"]
            osm.at[io, "confianza"] = f["confianza"]
        if sin_nombre:
            osm.at[io, "nombre"] = f["nombre"]
        if not osm.at[io, "web"] and isinstance(f["web"], str):
            osm.at[io, "web"] = f["web"]
        if not osm.at[io, "telefono"] and isinstance(f["telefono"], str):
            osm.at[io, "telefono"] = f["telefono"]
        if not osm.at[io, "calle"] and isinstance(f["direccion"], str):
            osm.at[io, "calle"] = f["direccion"]
            osm.at[io, "numero"] = ""
            osm.at[io, "cp"] = f["cp"] if isinstance(f["cp"], str) else ""
            osm.at[io, "municipio"] = f["municipio"] if isinstance(f["municipio"], str) else ""
        servicios[io] |= f["servicios_set"]
    osm["servicios"] = [ordenar(s) for s in servicios]

    solo = ov.drop(index=list(usados_ov))
    nuevos = gpd.GeoDataFrame({
        "id": "o-" + solo["id"].astype(str), "osm_id": "", "overture_id": solo["id"].astype(str),
        "nombre": solo["nombre"], "leisure": "", "tipo": solo["tipo"],
        "calle": solo["direccion"].fillna(""), "numero": "", "cp": solo["cp"].fillna(""), "municipio": solo["municipio"].fillna(""),
        "web": solo["web"].fillna(""), "telefono": solo["telefono"].fillna(""), "operador": "", "titularidad": "",
        "marca": solo["marca"].fillna(""), "superficie_m2": 0.0, "servicios": [ordenar(s) for s in solo["servicios_set"]],
        "fuente": "Overture", "confianza": solo["confianza"].round(2),
        "lon": solo["lon"].round(6), "lat": solo["lat"].round(6),
    }, geometry=solo.geometry.values, crs=4326)

    total = pd.concat([osm.drop(columns="nombre_norm"), nuevos], ignore_index=True)
    total = gpd.GeoDataFrame(total, geometry="geometry", crs=4326)
    resumen = {
        "overture_lugares": int(len(ov)),
        "ambas": int((total["fuente"] == "Ambas").sum()),
        "solo_osm": int((total["fuente"] == "OpenStreetMap").sum()),
        "solo_overture": int((total["fuente"] == "Overture").sum()),
    }
    return total, resumen


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "descargar":
        print("Overture", descargar(sys.argv[2]))
    else:
        raise SystemExit(__doc__)
