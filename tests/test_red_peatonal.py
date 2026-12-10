"""Prueba del troceado con un pequeño extracto OSM sintético (sin internet)."""
import json
import sys
from pathlib import Path

import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "procesar"))
import red_peatonal as rp  # noqa: E402

OSM = """<?xml version='1.0' encoding='UTF-8'?>
<osm version="0.6" generator="prueba">
  <node id="1" lat="40.4500" lon="-3.7040" version="1"/>
  <node id="2" lat="40.4510" lon="-3.7040" version="1"/>
  <node id="3" lat="40.4520" lon="-3.7030" version="1"/>
  <node id="4" lat="40.4530" lon="-3.7020" version="1"/>
  <node id="5" lat="40.4490" lon="-3.7001" version="1"/>
  <node id="6" lat="40.4490" lon="-3.6999" version="1"/>
  <way id="10" version="1"><nd ref="1"/><nd ref="2"/><nd ref="3"/><tag k="highway" v="residential"/></way>
  <way id="11" version="1"><nd ref="3"/><nd ref="4"/><tag k="highway" v="footway"/></way>
  <way id="12" version="1"><nd ref="1"/><nd ref="4"/><tag k="highway" v="motorway"/></way>
  <way id="13" version="1"><nd ref="2"/><nd ref="4"/><tag k="highway" v="cycleway"/></way>
  <way id="14" version="1"><nd ref="1"/><nd ref="3"/><tag k="highway" v="service"/><tag k="access" v="private"/></way>
  <way id="15" version="1"><nd ref="2"/><nd ref="3"/><tag k="highway" v="pedestrian"/><tag k="area" v="yes"/></way>
  <way id="16" version="1"><nd ref="5"/><nd ref="6"/><tag k="highway" v="path"/></way>
  <way id="17" version="1"><nd ref="4"/><nd ref="5"/><tag k="highway" v="primary"/><tag k="foot" v="no"/></way>
  <way id="18" version="1"><nd ref="1"/><nd ref="2"/><tag k="building" v="yes"/></way>
</osm>
"""


def test_troceado(tmp_path):
    entrada = tmp_path / "prueba.osm"
    entrada.write_text(OSM)
    rp.main(str(entrada), str(tmp_path / "salida"))
    indice = json.loads((tmp_path / "salida" / "indice.json").read_text())
    # vías 10 (2 tramos), 11 (1) y 16 (1); el resto se excluye
    assert indice["vias"] == 3 and indice["tramos"] == 4
    # la vía 16 cruza el límite de tesela en lon -3.7: va a la tesela de su nodo inicial
    ix_a, iy = rp.tesela(-3.704, 40.45)
    assert rp.tesela(-3.7001, 40.449)[0] == ix_a
    assert rp.tesela(-3.6999, 40.449)[0] == ix_a + 1
    t = pq.read_table(tmp_path / "salida" / f"t_{ix_a}_{iy}.parquet").to_pandas()
    assert set(zip(t.u, t.v)) == {(1, 2), (2, 3), (3, 4), (5, 6)}
    assert abs(t.loc[t.u == 1, "lat_u"].iloc[0] - 40.45) < 1e-5


def test_filtro():
    assert rp.transitable_a_pie({"highway": "residential"})
    assert rp.transitable_a_pie({"highway": "steps"})
    assert not rp.transitable_a_pie({"highway": "motorway_link"})
    assert not rp.transitable_a_pie({"highway": "residential", "access": "private"})
    assert not rp.transitable_a_pie({})
