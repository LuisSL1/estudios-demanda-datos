import time, re, requests
from pyproj import Transformer
H = {"User-Agent": "estudios-demanda-centros-deportivos/0.1"}
tr = Transformer.from_crs(4326, 25830, always_xy=True)
x, y = tr.transform(-3.704515, 40.448058)
for lado in (500, 1000, 2000):
    bbox = f"{x-lado/2:.0f},{y-lado/2:.0f},{x+lado/2:.0f},{y+lado/2:.0f}"
    for tipo in ("BU.BUILDING", "BU.BUILDINGPART"):
        t = time.time()
        try:
            r = requests.get("https://ovc.catastro.meh.es/INSPIRE/wfsBU.aspx", params={"service": "wfs", "version": "2.0.0",
                "request": "getfeature", "typenames": tipo, "bbox": bbox, "srsname": "EPSG::25830"}, headers=H, timeout=180)
            txt = r.text
            n = txt.count("<bu-core2d:Building ") + txt.count("<bu-core2d:BuildingPart ")
            print(tipo, lado, "m", r.status_code, len(txt)//1024, "KB", n, "objetos", round(time.time()-t, 1), "s")
            if r.status_code != 200 or n == 0:
                print(txt[:600])
            if lado == 500 and tipo == "BU.BUILDING":
                i = txt.find("<bu-core2d:Building ")
                print(re.sub(r"<gml:posList>.*?</gml:posList>", "<posList…/>", txt[i:i+5000], flags=re.S))
        except Exception as e:
            print(tipo, lado, "ERROR", e, round(time.time()-t, 1))
        time.sleep(2)
