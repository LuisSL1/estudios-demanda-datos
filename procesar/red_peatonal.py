"""Trocea la red peatonal de OpenStreetMap de España en teselas pequeñas.

Uso:
    python procesar/red_peatonal.py ENTRADA.osm.pbf CARPETA_SALIDA

Entrada: un extracto de OpenStreetMap (p. ej. spain-latest.osm.pbf de Geofabrik,
idealmente prefiltrado con `osmium tags-filter ENTRADA w/highway`).

Salida, en CARPETA_SALIDA:
- t_{ix}_{iy}.parquet: tramos de calle transitables a pie de cada tesela de
  TESELA_GRADOS × TESELA_GRADOS. Columnas: u, v (id de nodo OSM) y
  lon_u, lat_u, lon_v, lat_v. Cada tramo va en la tesela de su nodo inicial.
- indice.json: versión, fecha de los datos y lista de teselas con nº de tramos.

El criterio de "transitable a pie" es el mismo que usa la app al consultar
Overpass (y el de OSMnx, network_type="walk").
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import numpy as np
import osmium
import pyarrow as pa
import pyarrow.parquet as pq

TESELA_GRADOS = 0.3  # ≈ 25 × 33 km; ~700 teselas en España (límite de GitHub: 1.000 archivos por versión)
ORIGEN_LON, ORIGEN_LAT = -19.0, 27.0  # esquina suroeste (incluye Canarias)

# Valores de "highway" que NO se recorren a pie (coincidencia parcial, como el filtro regex de Overpass)
HIGHWAY_EXCLUIDOS = ("abandoned", "bus_guideway", "construction", "cycleway", "motor", "no", "planned",
                     "platform", "proposed", "raceway", "razed", "rest_area", "services")


def transitable_a_pie(tags) -> bool:
    hw = tags.get("highway")
    if not hw:
        return False
    if "yes" in (tags.get("area") or ""):
        return False
    if any(x in hw for x in HIGHWAY_EXCLUIDOS):
        return False
    if "no" in (tags.get("foot") or ""):
        return False
    if "private" in (tags.get("service") or "") or "private" in (tags.get("access") or ""):
        return False
    return True


def tesela(lon, lat):
    """Índices de tesela (funciona con escalares y con arrays de numpy)."""
    return (np.floor((np.asarray(lon) - ORIGEN_LON) / TESELA_GRADOS).astype(np.int32),
            np.floor((np.asarray(lat) - ORIGEN_LAT) / TESELA_GRADOS).astype(np.int32))


class Acumulador:
    """Guarda los tramos en bloques de numpy para no llenar la memoria de objetos Python."""

    BLOQUE = 1_000_000

    def __init__(self):
        self.bloques = []
        self._nuevo()

    def _nuevo(self):
        self.ids = np.empty((self.BLOQUE, 2), dtype=np.int64)
        self.coords = np.empty((self.BLOQUE, 4), dtype=np.float32)  # ≈2 cm de precisión
        self.n = 0

    def anadir(self, u, v, lon_u, lat_u, lon_v, lat_v):
        if self.n == self.BLOQUE:
            self.bloques.append((self.ids, self.coords))
            self._nuevo()
        self.ids[self.n] = (u, v)
        self.coords[self.n] = (lon_u, lat_u, lon_v, lat_v)
        self.n += 1

    def arrays(self):
        bloques = self.bloques + [(self.ids[: self.n], self.coords[: self.n])]
        self.bloques = []  # liberamos memoria a medida que se concatena
        ids = np.concatenate([b[0] for b in bloques])
        coords = np.concatenate([b[1] for b in bloques])
        return ids, coords


def leer_tramos(entrada: str) -> tuple[np.ndarray, np.ndarray, int]:
    acc = Acumulador()
    vias = 0
    procesador = osmium.FileProcessor(entrada).with_locations()
    for o in procesador:
        if not o.is_way() or not transitable_a_pie(o.tags):
            continue
        previo = None
        for nodo in o.nodes:
            if not nodo.location.valid():
                previo = None
                continue
            actual = (nodo.ref, nodo.location.lon, nodo.location.lat)
            if previo is not None and previo[0] != actual[0]:
                acc.anadir(previo[0], actual[0], previo[1], previo[2], actual[1], actual[2])
            previo = actual
        vias += 1
    ids, coords = acc.arrays()
    del acc
    return ids, coords, vias


def escribir_teselas(ids: np.ndarray, coords: np.ndarray, salida: Path) -> dict[str, int]:
    salida.mkdir(parents=True, exist_ok=True)
    ix, iy = tesela(coords[:, 0], coords[:, 1])
    clave = ix.astype(np.int64) * 100_000 + iy
    del ix, iy
    orden = np.argsort(clave, kind="stable")  # no reordenamos los datos enteros: solo los índices
    clave_ord = clave[orden]
    cortes = np.flatnonzero(np.diff(clave_ord)) + 1
    resumen = {}
    for ini, fin in zip(np.r_[0, cortes], np.r_[cortes, len(clave_ord)]):
        if fin <= ini:
            continue
        idx = np.sort(orden[ini:fin])
        c = int(clave_ord[ini])
        if c < 0:  # fuera del área prevista (al oeste o al sur del origen): se ignora
            continue
        nombre = f"{c // 100_000}_{c % 100_000}"
        sub_ids, sub_c = ids[idx], coords[idx]
        tabla = pa.table({
            "u": sub_ids[:, 0], "v": sub_ids[:, 1],
            "lon_u": sub_c[:, 0], "lat_u": sub_c[:, 1], "lon_v": sub_c[:, 2], "lat_v": sub_c[:, 3],
        })
        pq.write_table(tabla, salida / f"t_{nombre}.parquet", compression="zstd", compression_level=9)
        resumen[nombre] = int(fin - ini)
    return resumen


def fecha_datos(entrada: str) -> str | None:
    try:
        cab = osmium.io.Reader(entrada, osmium.osm.osm_entity_bits.NOTHING).header()
        marca = cab.get("osmosis_replication_timestamp")
        return marca[:10] if marca else None
    except Exception:  # noqa: BLE001
        return None


def main(entrada: str, carpeta: str) -> None:
    salida = Path(carpeta)
    ids, coords, vias = leer_tramos(entrada)
    if len(ids) == 0:
        sys.exit("No se ha encontrado ninguna calle: revisa el archivo de entrada.")
    teselas = escribir_teselas(ids, coords, salida)
    indice = {
        "version": dt.date.today().isoformat(),
        "fecha_osm": fecha_datos(entrada),
        "fuente": "OpenStreetMap (© colaboradores de OpenStreetMap, ODbL) vía Geofabrik",
        "tesela_grados": TESELA_GRADOS,
        "origen": [ORIGEN_LON, ORIGEN_LAT],
        "vias": vias,
        "tramos": int(len(ids)),
        "teselas": teselas,
    }
    (salida / "indice.json").write_text(json.dumps(indice, ensure_ascii=False, indent=1))
    print(f"{vias:,} vías, {len(ids):,} tramos, {len(teselas)} teselas")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
