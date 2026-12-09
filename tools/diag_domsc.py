"""Diagnóstico: mostra o formato dos dados abertos do DOM/SC (CKAN do CIGA)."""
import io, json, urllib.request, zipfile

BASE = "https://dados.ciga.sc.gov.br/api/3/action/"


def get(url, raw=False):
    req = urllib.request.Request(url, headers={"User-Agent": "siga-licitacao"})
    with urllib.request.urlopen(req, timeout=120) as r:
        b = r.read()
    return b if raw else json.loads(b)


r = get(BASE + "package_search?q=domsc&rows=5&sort=metadata_modified%20desc")
for p in r["result"]["results"]:
    print("PACOTE", p["name"], p.get("metadata_modified"), len(p.get("resources", [])))
pk = r["result"]["results"][0]
res = sorted(pk["resources"], key=lambda x: x.get("created") or "")
for x in res[-3:]:
    print("RECURSO", x.get("name"), x.get("format"), x.get("url"), x.get("size"))
url = res[-1]["url"]
b = get(url, raw=True)
print("BAIXADO", len(b), "bytes")
z = zipfile.ZipFile(io.BytesIO(b))
for n in z.namelist()[:10]:
    print("ARQ", n, z.getinfo(n).file_size)
n = z.namelist()[0]
txt = z.read(n).decode("utf-8", "replace")
print("INICIO\n" + txt[:3000])
import collections, re
js = json.loads(txt)["autopublicacoes"]
print("TOTAL", len(js))
print("CATEGORIAS", collections.Counter(x.get("categoria") for x in js).most_common(40))
for x in js:
    if "licita" in (x.get("categoria") or "").lower():
        t = re.sub(r"<[^>]+>", " ", x.get("texto") or "")
        t = re.sub(r"\s+", " ", t)
        print("EXEMPLO", {k: v for k, v in x.items() if k != "texto"})
        print("TEXTO", t[:1500])
        break
