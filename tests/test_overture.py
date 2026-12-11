import importlib.util
import sys
from pathlib import Path

import geopandas as gpd
import pandas as pd

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "procesar"))
spec = importlib.util.spec_from_file_location("overture_datos", RAIZ / "procesar" / "overture.py")
ov = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ov)


def lugar(i, nombre, cat, lon, lat, conf=0.9, estado=None, web=None, direccion=None):
    return {"id": f"ov{i}", "nombre": nombre, "categoria": cat, "alternativas": "", "confianza": conf, "estado": estado,
            "web": web, "telefono": None, "direccion": direccion, "cp": "28020", "municipio": "Madrid", "marca": None,
            "origen": "meta", "lon": lon, "lat": lat}


def osm():
    df = pd.DataFrame([
        {"osm_id": "n1", "nombre": "Basic-Fit Bravo Murillo", "leisure": "fitness_centre", "tipo": "Gimnasio", "calle": "", "numero": "",
         "cp": "", "municipio": "", "web": "", "telefono": "", "operador": "", "titularidad": "", "marca": "", "superficie_m2": 0.0,
         "servicios": "Sala fitness", "lon": -3.7000, "lat": 40.4500},
        {"osm_id": "w2", "nombre": "", "leisure": "sports_centre", "tipo": "Centro deportivo", "calle": "", "numero": "",
         "cp": "", "municipio": "", "web": "", "telefono": "", "operador": "", "titularidad": "", "marca": "", "superficie_m2": 5000.0,
         "servicios": "", "lon": -3.7100, "lat": 40.4500},
    ])
    return gpd.GeoDataFrame(df, geometry=gpd.points_from_xy(df.lon, df.lat), crs=4326)


def test_preparar_filtra_y_quita_duplicados():
    df = pd.DataFrame([
        lugar(1, "Basic-Fit", "gym", -3.7003, 40.4501, web="https://basic-fit.com", direccion="Calle Bravo Murillo 10"),
        lugar(2, "Basic-Fit", "gym", -3.7004, 40.4502, conf=0.7),                     # duplicado a 30 m
        lugar(3, "Yoga Sol", "yoga_studio", -3.69, 40.46, conf=0.4),                   # poca confianza
        lugar(4, "Cerrado Gym", "gym", -3.69, 40.46, estado="permanently_closed"),
        lugar(5, "Club X", "sport_or_recreation_club", -3.69, 40.46, conf=0.6),        # genérica con poca confianza
        lugar(6, "Construcciones Piscinas SL", "swimming_pool", -3.69, 40.46),
        lugar(7, "Pádel Indoor Norte", "sport_or_fitness_facility", -3.705, 40.455, conf=0.8),
        lugar(8, "Polideportivo Sur", "sports_complex", -3.7101, 40.4501, conf=0.8),  # junto al de OSM sin nombre
    ])
    g = ov.preparar(df)
    assert sorted(g["nombre"]) == ["Basic-Fit", "Polideportivo Sur", "Pádel Indoor Norte"]
    assert g.set_index("nombre").at["Pádel Indoor Norte", "servicios_set"] == {"Pistas de pádel"}
    assert g.set_index("nombre").at["Pádel Indoor Norte", "tipo"] == "Centro deportivo"


def test_cruzar():
    df = pd.DataFrame([
        lugar(1, "Basic-Fit", "gym", -3.7003, 40.4501, web="https://basic-fit.com", direccion="Calle Bravo Murillo 10"),
        lugar(7, "Pádel Indoor Norte", "sport_or_fitness_facility", -3.705, 40.455, conf=0.8),
        lugar(8, "Polideportivo Sur", "sports_complex", -3.7101, 40.4501, conf=0.8),
    ])
    total, res = ov.cruzar(osm(), ov.preparar(df))
    t = total.set_index("id")
    assert res == {"overture_lugares": 3, "ambas": 2, "solo_osm": 0, "solo_overture": 1}
    assert t.at["n1", "fuente"] == "Ambas" and t.at["n1", "web"] == "https://basic-fit.com"
    assert t.at["n1", "calle"] == "Calle Bravo Murillo 10"
    assert t.at["w2", "nombre"] == "Polideportivo Sur"   # el de OSM sin nombre toma el de Overture
    assert t.at["o-ov7", "fuente"] == "Overture" and t.at["o-ov7", "servicios"] == "Pistas de pádel"


def test_parecidos():
    assert ov.parecidos("basic fit bravo murillo", "basic fit")
    assert ov.parecidos("go fit vallehermoso", "gofit vallehermoso")
    assert not ov.parecidos("gimnasio sol", "gimnasio luna")
