"""Diagnóstico: lista contratações do PNCP de um município (código IBGE) e procura um termo.
Uso: python3 ferramentas/diagnostico.py IBGE UF TERMO"""
import json, sys, time, urllib.parse, urllib.request
from datetime import date, timedelta
ibge, uf, termo = sys.argv[1], sys.argv[2], sys.argv[3].lower()
H = {"User-Agent": "siga-licitacao/1.0", "Accept": "application/json"}
def get(url):
    for t in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=H), timeout=60) as r:
                b = r.read()
                return json.loads(b) if b.strip() else None
        except urllib.error.HTTPError as e:
            if e.code in (400, 404, 422, 204): print("  HTTP", e.code, url); return None
            time.sleep(10 * (t + 1))
        except Exception as e:
            print("  erro", e); time.sleep(5)
hoje = date.today()
achados = {}
for mod in [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13]:
    for rot, base, p in [
        ("abertas", "https://pncp.gov.br/api/consulta/v1/contratacoes/proposta", {"dataFinal": (hoje + timedelta(days=120)).strftime("%Y%m%d")}),
        ("publicadas", "https://pncp.gov.br/api/consulta/v1/contratacoes/publicacao", {"dataInicial": (hoje - timedelta(days=60)).strftime("%Y%m%d"), "dataFinal": hoje.strftime("%Y%m%d")}),
    ]:
        pag = 1
        while pag <= 20:
            q = {**p, "codigoModalidadeContratacao": mod, "uf": uf, "codigoMunicipioIbge": ibge, "pagina": pag, "tamanhoPagina": 50}
            js = get(base + "?" + urllib.parse.urlencode(q))
            if not js: break
            for it in js.get("data") or []:
                k = it.get("numeroControlePNCP")
                achados[k] = (rot, mod, it.get("dataPublicacaoPncp"), it.get("dataEncerramentoProposta"), (it.get("unidadeOrgao") or {}).get("municipioNome"), it.get("objetoCompra"))
            if pag >= (js.get("totalPaginas") or 1): break
            pag += 1
            time.sleep(0.5)
print(f"{len(achados)} contratações no PNCP para IBGE {ibge}")
for k, v in sorted(achados.items(), key=lambda x: str(x[1][2])):
    marca = "  <<<" if termo in (v[5] or "").lower() else ""
    print(k, v[0], "mod", v[1], "pub", v[2], "encerra", v[3], v[4], "|", (v[5] or "")[:160], marca)
