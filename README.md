# Datos de la app de estudios de demanda

Red peatonal de España (calles, aceras, caminos y pasos transitables a pie) a partir de
OpenStreetMap, troceada en teselas de 0,3° × 0,3° (≈ 25 × 33 km) para que la app
[estudios-demanda](https://github.com/LuisSL1/estudios-demanda) descargue solo la zona que necesita.

## Dónde están los datos

En las **Releases** de este repositorio. La app siempre lee la versión marcada como *Latest*:

- `indice.json`: fecha de los datos y lista de teselas.
- `t_{ix}_{iy}.parquet`: tramos de calle de cada tesela (ids de nodo y coordenadas).

## Actualización automática

La tarea [`Actualizar red peatonal de España`](.github/workflows/actualizar-red.yml):

- se ejecuta el día 1 de cada mes y **regenera los datos si la última versión tiene más de ~6 meses**;
- descarga `spain-latest.osm.pbf` de Geofabrik, filtra las vías y las trocea (`procesar/red_peatonal.py`);
- publica una versión nueva (primero como borrador y, cuando está completa, como *Latest*) y conserva las 2 últimas.

Para actualizar a mano: pestaña **Actions** → *Actualizar red peatonal de España* → **Run workflow**.

## Licencia de los datos

© colaboradores de OpenStreetMap. Datos disponibles bajo la
[Open Database License (ODbL)](https://www.openstreetmap.org/copyright).
