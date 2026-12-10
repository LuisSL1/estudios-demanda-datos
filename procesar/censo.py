"""Prepara los datos del INE por sección censal para toda España, en un archivo por provincia.

Uso:
    python procesar/censo.py CARPETA_SALIDA

Fuentes (INE):
- Atlas de Distribución de Renta de los Hogares (ADRH): población, estructura de edad,
  hogares y renta por sección censal (último año publicado).
- Contornos de las secciones censales (OGC API Features del INE), del mismo año de
  padrón que los datos de renta, para que los códigos de sección coincidan.

Salida, en CARPETA_SALIDA:
- censo_{PP}.parquet: GeoParquet (EPSG:4326) con una fila por sección de la provincia PP.
- censo_indice.json: año de los datos, capa de secciones usada y, por provincia,
  rectángulo (bbox), nº de secciones y población.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import time
from pathlib import Path

import geopandas as gpd
import pandas as pd

import ine

COLUMNAS = ["seccion", "poblacion", "renta_persona", "renta_hogar", "edad_media", "pct_menor_18",
            "pct_65_mas", "tamano_hogar", "pct_unipersonal"]


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def descargar_adrh_espana() -> tuple[pd.DataFrame, dict]:
    """Todas las tablas ADRH por sección (renta y demografía de cada provincia), unidas."""
    tablas = ine.tablas_adrh().sort_values("Id", ascending=False)
    log(f"{len(tablas)} tablas ADRH a nivel de sección")
    por_tipo: dict[str, list[pd.DataFrame]] = {"renta": [], "demografia": []}
    anyos: dict[str, int] = {}
    vistas: set[tuple[str, str]] = set()  # (provincia, tipo): nos quedamos con la tabla más reciente
    for i, t in enumerate(tablas.itertuples(), 1):
        df = ine.descargar_adrh(int(t.Id))
        if df.empty:
            log(f"  tabla {t.Id}: vacía, se ignora")
            continue
        provincias = set(df["seccion"].str[:2])
        clave = (min(provincias), t.tipo)
        if clave in vistas:
            log(f"  tabla {t.Id}: duplicada para provincia {clave[0]} ({t.tipo}), se ignora")
            continue
        vistas.add(clave)
        por_tipo[t.tipo].append(df)
        for k, v in df.attrs.get("anyos", {}).items():
            anyos[k] = max(anyos.get(k, 0), v)
        log(f"  {i}/{len(tablas)} tabla {t.Id} ({t.tipo}) provincia {clave[0]}: {len(df)} secciones")
    renta = pd.concat(por_tipo["renta"], ignore_index=True).drop_duplicates("seccion")
    demo = pd.concat(por_tipo["demografia"], ignore_index=True).drop_duplicates("seccion")
    datos = renta.merge(demo, on="seccion", how="outer", suffixes=("", "_dup"))
    datos = datos[[c for c in datos.columns if not c.endswith("_dup")]]
    return datos, anyos


# España (con Canarias, Baleares, Ceuta y Melilla) en cuadrados de 1° × 1°: el INE no
# aguanta una única petición con todas las secciones, pero sí peticiones por zona.
EXTENSION = (-18.5, 27.5, 4.5, 44.0)
LADO = 1.0


def descargar_contornos(coleccion: str, extension=EXTENSION, lado=LADO, rondas: int = 3) -> gpd.GeoDataFrame:
    import math
    x0, y0, x1, y1 = extension
    celdas = [(x0 + i * lado, y0 + j * lado, x0 + (i + 1) * lado, y0 + (j + 1) * lado)
              for i in range(math.ceil((x1 - x0) / lado)) for j in range(math.ceil((y1 - y0) / lado))]
    partes, pendientes = [], celdas
    for ronda in range(1, rondas + 1):
        fallidas = []
        for k, c in enumerate(pendientes, 1):
            try:
                g = ine.secciones_en_bbox(coleccion, c, limite=500, vacio_ok=True)
            except Exception as e:  # noqa: BLE001
                log(f"  celda {c}: {e}")
                fallidas.append(c)
                continue
            if len(g):
                partes.append(g)
            if k % 50 == 0:
                log(f"  ronda {ronda}: {k}/{len(pendientes)} celdas, {sum(len(p) for p in partes):,} secciones (con repetidas)")
        if not fallidas:
            break
        log(f"  {len(fallidas)} celdas fallidas; se reintentan tras una pausa")
        time.sleep(60)
        pendientes = fallidas
    else:
        sys.exit(f"No se pudieron descargar {len(fallidas)} celdas de secciones del INE")
    # una sección que cruza el borde de una celda aparece en las dos: nos quedamos con una
    return gpd.GeoDataFrame(pd.concat(partes, ignore_index=True), crs="EPSG:4326").drop_duplicates("seccion")


def main(carpeta: str) -> None:
    salida = Path(carpeta)
    salida.mkdir(parents=True, exist_ok=True)

    log("Descargando Atlas de Renta (ADRH) de todas las provincias…")
    datos, anyos = descargar_adrh_espana()
    anyo_renta = max(anyos.values())
    log(f"ADRH: {len(datos):,} secciones, años por indicador {anyos}")

    log("Descargando contornos de secciones censales…")
    colecciones = ine.listar_colecciones()
    coleccion = ine.elegir_coleccion(colecciones, anyo_renta + 1)  # padrón a 1 de enero del año siguiente
    log(f"Capa elegida: {coleccion} (de {len(colecciones)} disponibles)")
    secciones = descargar_contornos(coleccion)
    log(f"Contornos: {len(secciones):,} secciones")

    gdf = secciones.merge(datos[[c for c in COLUMNAS if c in datos.columns]], on="seccion", how="left")
    cobertura = gdf["poblacion"].notna().mean()
    log(f"Secciones con datos del ADRH: {cobertura:.1%}")
    if cobertura < 0.9:
        sys.exit(f"Cobertura demasiado baja ({cobertura:.1%}): capa {coleccion} y ADRH {anyo_renta} no casan.")

    gdf["provincia"] = gdf["seccion"].str[:2]
    provincias = {}
    for prov, sub in gdf.groupby("provincia"):
        sub = sub.drop(columns="provincia").reset_index(drop=True)
        sub.to_parquet(salida / f"censo_{prov}.parquet", compression="zstd", index=False)
        provincias[prov] = {
            "bbox": [round(float(v), 6) for v in sub.total_bounds],
            "secciones": int(len(sub)),
            "poblacion": int(sub["poblacion"].fillna(0).sum()),
        }
    indice = {
        "version": dt.date.today().isoformat(),
        "anyo_renta": int(anyo_renta),
        "anyos_indicadores": {k: int(v) for k, v in anyos.items()},
        "capa_secciones": coleccion,
        "cobertura": round(float(cobertura), 4),
        "fuente": "INE: Atlas de Distribución de Renta de los Hogares y cartografía de secciones censales",
        "provincias": provincias,
    }
    (salida / "censo_indice.json").write_text(json.dumps(indice, ensure_ascii=False, indent=1))
    log(f"Listo: {len(provincias)} provincias, {len(gdf):,} secciones, "
        f"{sum(p['poblacion'] for p in provincias.values()):,} habitantes")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
