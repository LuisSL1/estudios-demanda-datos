"""Prueba de censo.py con respuestas del INE simuladas (sin internet)."""
import json
import sys
from pathlib import Path

import geopandas as gpd
import pandas as pd
from shapely.geometry import box

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "procesar"))
import censo  # noqa: E402
import ine  # noqa: E402

RENTA = """Municipios;Distritos;Secciones;Indicadores de renta media y mediana;Periodo;Total
47186 Valladolid;4718601 Valladolid distrito 01;4718601001 Valladolid sección 01001;Renta neta media por persona;2024;18.250
47186 Valladolid;4718601 Valladolid distrito 01;4718601002 Valladolid sección 01002;Renta neta media por persona;2024;12.000
28079 Madrid;2807901 Madrid distrito 01;2807901001 Madrid sección 01001;Renta neta media por persona;2024;25.000
"""
DEMO = """Municipios;Distritos;Secciones;Indicadores demográficos;Periodo;Total
47186 Valladolid;4718601 Valladolid distrito 01;4718601001 Valladolid sección 01001;Población;2024;1.000
47186 Valladolid;4718601 Valladolid distrito 01;4718601002 Valladolid sección 01002;Población;2024;3.000
28079 Madrid;2807901 Madrid distrito 01;2807901001 Madrid sección 01001;Población;2024;2.000
"""


def test_censo(tmp_path, monkeypatch):
    monkeypatch.setattr(ine, "tablas_adrh", lambda: pd.DataFrame({"Id": [2, 1], "Nombre": ["r", "d"], "tipo": ["renta", "demografia"]}))
    monkeypatch.setattr(ine, "descargar_adrh", lambda i: ine.parsear_adrh(ine._leer_csv_ine((RENTA if i == 2 else DEMO).encode())))
    monkeypatch.setattr(ine, "listar_colecciones", lambda: [{"id": "x:S25", "titulo": "Secciones_2025"}, {"id": "x:S26", "titulo": "Secciones_2026"}])
    elegidas = []

    def secciones(coleccion, bbox, progreso=None, limite=1000, vacio_ok=False):
        elegidas.append(coleccion)
        if not (bbox[0] <= -4.7 <= bbox[2] and bbox[1] <= 41.65 <= bbox[3]) and not (bbox[0] <= -3.7 <= bbox[2] and bbox[1] <= 40.41 <= bbox[3]):
            return gpd.GeoDataFrame({"seccion": []}, geometry=[], crs="EPSG:4326")
        return gpd.GeoDataFrame({"seccion": ["4718601001", "4718601002", "2807901001"]},
                                geometry=[box(-4.73, 41.65, -4.72, 41.66), box(-4.72, 41.65, -4.71, 41.66), box(-3.71, 40.41, -3.70, 40.42)],
                                crs="EPSG:4326")
    monkeypatch.setattr(ine, "secciones_en_bbox", secciones)
    censo.main(str(tmp_path))
    assert set(elegidas) == {"x:S25"}  # capa del padrón siguiente al año de renta (2024 → 2025)
    indice = json.loads((tmp_path / "censo_indice.json").read_text())
    assert indice["anyo_renta"] == 2024 and set(indice["provincias"]) == {"47", "28"}
    assert indice["provincias"]["47"]["poblacion"] == 4000
    va = gpd.read_parquet(tmp_path / "censo_47.parquet")
    assert va.crs.to_epsg() == 4326 and set(va["seccion"]) == {"4718601001", "4718601002"}
    assert va.set_index("seccion").loc["4718601001", "renta_persona"] == 18250
