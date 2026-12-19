"""Prepara o histórico para o app: historico.json reduzido (com um resumo dos itens para a busca)
e os itens/vencedores em 64 pacotes hist/NN.json (crc32 do id % 64), lidos quando a ficha abre.
Uso: python3 empacotar_historico.py PASTA_DESTINO"""
import json
import sys
import zlib
from pathlib import Path

RES = Path(__file__).parent / "resultados"
dest = Path(sys.argv[1] if len(sys.argv) > 1 else "pub_hist")
(dest / "hist").mkdir(parents=True, exist_ok=True)
hist = {"atualizado": "", "itens": []}
for f in sorted(RES.glob("historico_??.json")) + [RES / "historico_TCERS.json"]:
    if not f.exists():
        continue
    j = json.loads(f.read_text(encoding="utf-8"))
    hist["itens"] += j["itens"]
    hist["atualizado"] = max(hist["atualizado"], j.get("atualizado") or "")
try:
    itens = json.loads((RES / "historico_itens.json").read_text(encoding="utf-8"))
except Exception:
    itens = {}
try:
    itens.update(json.loads((RES / "historico_itens_tce.json").read_text(encoding="utf-8")))
except Exception:
    pass
campos = ["id", "fonte", "objeto", "orgao", "uf", "municipio", "uasg", "modalidade", "numero", "valor", "homologado", "abertura",
          "encerramento", "publicado", "situacao", "link", "compat", "tipo"]
saida = []
for h in hist["itens"]:
    r = {c: h.get(c) for c in campos if h.get(c) not in (None, "")}
    r["objeto"] = (r.get("objeto") or "")[:300]
    ls = itens.get(h["id"])
    if ls:
        vistos, palavras = set(), []
        for l in ls:
            for w in (l[1] or "").split()[:8]:
                k = w.lower()
                if len(k) > 3 and k not in vistos:
                    vistos.add(k)
                    palavras.append(w)
        r["w"] = " ".join(palavras)[:350]
        r["ni"] = len(ls)
        r["nv"] = sum(1 for l in ls if l[5])
    saida.append(r)
(dest / "historico.json").write_text(json.dumps({"atualizado": hist.get("atualizado"), "itens": saida}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
pac = {f"{i:02d}": {} for i in range(64)}
for k, v in itens.items():
    pac[f"{zlib.crc32(k.encode('utf-8')) % 64:02d}"][k] = v
for n, c in pac.items():
    (dest / "hist" / f"{n}.json").write_text(json.dumps(c, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
# Base de preços para a ficha (Histórico, Concorrência, Preços praticados de cada item)
por_id = {h["id"]: h for h in hist["itens"]}
ed, linhas = [], []
for k, ls in itens.items():
    h = por_id.get(k, {})
    data = (h.get("encerramento") or h.get("abertura") or h.get("publicado") or "")[:10]
    e = len(ed)
    ed.append([h.get("orgao") or "", h.get("uf") or "", h.get("municipio") or "", data, h.get("link") or "", k])
    for l in ls:
        if not (l[1] or "").strip():
            continue
        linhas.append([(l[1] or "")[:260], l[2], l[3] or "", l[4], l[5] or "", l[7], e])
(dest / "precos.json").write_text(json.dumps({"e": ed, "i": linhas}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
print(f"Histórico para o app: {len(saida)} editais, {len(itens)} com itens")
