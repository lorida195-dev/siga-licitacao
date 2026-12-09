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
try:
    js = json.loads(txt)
    item = js[0] if isinstance(js, list) else js
    print("CHAVES", list(item.keys()) if isinstance(item, dict) else type(item))
    if isinstance(js, list):
        print("TOTAL", len(js))
        for it in js[:200]:
            s = json.dumps(it, ensure_ascii=False)
            if "licita" in s.lower() or "pregão" in s.lower():
                print("EXEMPLO_LICITACAO", s[:2500])
                break
except Exception as e:
    print("nao e json", e)
