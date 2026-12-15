"""Busca textual no PNCP (mesma busca do site). Uso: python3 ferramentas/busca_pncp.py "texto" ["texto2" ...]"""
import json, sys, urllib.parse, urllib.request
H = {"User-Agent": "siga-licitacao/1.0", "Accept": "application/json"}
for q in sys.argv[1:]:
    url = "https://pncp.gov.br/api/search/?" + urllib.parse.urlencode({"q": q, "tipos_documento": "edital", "ordenacao": "-data", "pagina": 1, "tam_pagina": 20, "status": "todos"})
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=H), timeout=60) as r:
            js = json.loads(r.read())
    except Exception as e:
        print("erro", q, e); continue
    print(f"=== {q}: {js.get('total')} resultados")
    for it in js.get("items") or []:
        print(json.dumps({k: it.get(k) for k in ["numero_controle_pncp", "title", "orgao_nome", "unidade_nome", "municipio_nome", "uf", "modalidade_licitacao_nome", "data_publicacao_pncp", "data_fim_vigencia", "situacao_nome", "description"]}, ensure_ascii=False)[:700])
