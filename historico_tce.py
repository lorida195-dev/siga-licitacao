"""Histórico do TCE-RS (LicitaCon): editais do ano que combinam com o perfil, com itens, preços e vencedores.

Lê os CSVs do zip anual do TCE-RS já extraídos numa pasta (licitacao.csv, item.csv e, se houver,
licitante.csv / pessoas.csv para o nome do vencedor) e grava:
  resultados/historico_TCERS.json        editais (mesmo formato de historico_UF.json)
  resultados/historico_itens_tce.json    {id: [[n, descricao, qtd, un, vEstimado, fornecedor, documento, vHomologado], ...]}
Uso: python3 historico_tce.py PASTA_DOS_CSV"""
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

import radar

RES = Path(__file__).parent / "resultados"
MAX_ITENS = 200
LIMITE_BYTES = 80_000_000  # o GitHub recusa arquivos acima de 100 MB


def linhas(caminho):
    """Lê um CSV grande linha a linha (utf-8, senão latin-1); devolve (cabeçalho, iterador de listas)."""
    csv.field_size_limit(10_000_000)
    for enc in ("utf-8-sig", "latin-1"):
        try:
            with open(caminho, encoding=enc, newline="") as f:
                amostra = f.read(20000)
            sep = ";" if amostra.count(";") > amostra.count(",") else ","
            with open(caminho, encoding=enc, newline="") as f:
                for _ in csv.reader(f, delimiter=sep):
                    pass
            break
        except UnicodeDecodeError:
            continue
    f = open(caminho, encoding=enc, newline="")
    leitor = csv.reader(f, delimiter=sep)
    return next(leitor), leitor


def numero(v):
    try:
        return float(str(v).replace(",", "."))
    except Exception:
        return None


def ident(c):
    return f"TCERS-{c[0]}-{c[1]}-{c[2]}-{c[3]}"


def main(pasta):
    pasta = Path(pasta)
    perfil = json.loads((Path(__file__).parent / "config" / "perfil.json").read_text(encoding="utf-8"))
    cls = radar.Classificador(perfil)
    hoje = datetime.now(radar.FUSO).date().isoformat()

    cab, leitor = linhas(pasta / "licitacao.csv")
    print(f"licitacao.csv: colunas {cab}", flush=True)
    ix = {n: i for i, n in enumerate(cab)}
    g = lambda l, n: (l[ix[n]].strip() if n in ix and ix[n] < len(l) else "")
    editais, lidas = {}, 0
    for l in leitor:
        lidas += 1
        mod = g(l, "CD_TIPO_MODALIDADE")
        if mod not in radar.MODALIDADES_TCE:
            continue
        objeto = g(l, "DS_OBJETO")
        c = cls.classificar(objeto)
        if not c:
            continue
        chave = (g(l, "CD_ORGAO"), g(l, "NR_LICITACAO"), g(l, "ANO_LICITACAO"), mod)
        abertura = g(l, "DT_ABERTURA")[:10]
        link = g(l, "LINK_LICITACON_CIDADAO")
        orgao = g(l, "NM_ORGAO")
        fase = g(l, "CD_TIPO_FASE_ATUAL")
        editais[ident(chave)] = {
            "id": ident(chave),
            "fonte": "TCE-RS",
            "objeto": objeto,
            "orgao": orgao,
            "uf": "RS",
            "municipio": radar.municipio_do_orgao(orgao),
            "modalidade": radar.MODALIDADES_TCE.get(mod, mod),
            "numero": f"{chave[1]}/{chave[2]}",
            "valor": numero(g(l, "VL_LICITACAO")) or 0.0,
            "homologado": numero(g(l, "VL_HOMOLOGADO")) or 0.0,
            "abertura": abertura,
            "encerramento": abertura,
            "publicado": g(l, "DT_PUBLICACAO_EDITAL")[:10] or g(l, "DT_AUTUACAO")[:10],
            "situacao": "Edital publicado" if fase == "EPU" and abertura >= hoje else (f"Fase {fase}" if fase else ""),
            "link": link if link.startswith("http") else "https://portal.tce.rs.gov.br/aplicprod/f?p=50500:4:::NO:::",
            "compat": c["compat"],
            "grupos": c["grupos"],
            "tipo": radar.tipo_objeto(objeto),
        }
    print(f"TCE-RS histórico: {lidas} licitações lidas, {len(editais)} combinam com o perfil", flush=True)

    itens, docs = {}, set()
    if (pasta / "item.csv").exists():
        cab, leitor = linhas(pasta / "item.csv")
        ix = {}
        for i, n in enumerate(cab):
            ix.setdefault(n, i)
        doc_cols = [i for i, n in enumerate(cab) if n == "NR_DOCUMENTO"]
        g = lambda l, n: (l[ix[n]].strip() if n in ix and ix[n] < len(l) else "")
        for l in leitor:
            k = ident((g(l, "CD_ORGAO"), g(l, "NR_LICITACAO"), g(l, "ANO_LICITACAO"), g(l, "CD_TIPO_MODALIDADE")))
            if k not in editais:
                continue
            lst = itens.setdefault(k, [])
            if len(lst) >= MAX_ITENS:
                continue
            vh = numero(g(l, "VL_UNITARIO_HOMOLOGADO"))
            doc = ""
            if vh:
                for i in reversed(doc_cols):
                    if i < len(l) and l[i].strip():
                        doc = l[i].strip()
                        break
            if doc:
                docs.add(doc)
            lote, n = g(l, "NR_LOTE"), g(l, "NR_ITEM") or g(l, "NR_ITEM_ORIGINAL")
            lst.append([f"{lote}.{n}" if lote and lote not in ("0", "1") else n, g(l, "DS_ITEM")[:260],
                        numero(g(l, "QT_ITENS")), g(l, "SG_UNIDADE_MEDIDA"), numero(g(l, "VL_UNITARIO_ESTIMADO")),
                        "", doc, vh if vh else None])
        print(f"TCE-RS histórico: itens de {len(itens)} editais, {len(docs)} vencedores distintos", flush=True)

    nomes = {}
    for arq in ("licitante.csv", "pessoas.csv"):
        if not docs - set(nomes) or not (pasta / arq).exists():
            continue
        cab, leitor = linhas(pasta / arq)
        print(f"{arq}: colunas {cab}", flush=True)
        di = [i for i, n in enumerate(cab) if n == "NR_DOCUMENTO"]
        ni = [i for i, n in enumerate(cab) if n.startswith("NM_") and "ORGAO" not in n]
        if not di or not ni:
            continue
        for l in leitor:
            d = l[di[-1]].strip() if di[-1] < len(l) else ""
            if d in docs and d not in nomes:
                nm = next((l[i].strip() for i in ni if i < len(l) and l[i].strip()), "")
                if nm:
                    nomes[d] = nm
    print(f"TCE-RS histórico: nome de {len(nomes)} de {len(docs)} vencedores", flush=True)
    for lst in itens.values():
        for r in lst:
            if r[6]:
                r[5] = nomes.get(r[6], r[6])

    for k, e in editais.items():
        if not e["homologado"] and k in itens:
            t = sum((r[2] or 0) * (r[7] or 0) for r in itens[k])
            if t:
                e["homologado"] = round(t, 2)
    agora = datetime.now(radar.FUSO).strftime("%Y-%m-%d %H:%M")
    (RES / "historico_TCERS.json").write_text(json.dumps({"atualizado": agora, "itens": list(editais.values())},
                                              ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    txt = json.dumps(itens, ensure_ascii=False, separators=(",", ":"))
    if len(txt.encode("utf-8")) > LIMITE_BYTES:  # grande demais: fica só com os itens que têm vencedor
        itens = {k: [r for r in v if r[7]] for k, v in itens.items()}
        itens = {k: v for k, v in itens.items() if v}
        txt = json.dumps(itens, ensure_ascii=False, separators=(",", ":"))
    (RES / "historico_itens_tce.json").write_text(txt, encoding="utf-8")
    print(f"TCE-RS histórico: {len(editais)} editais, {len(itens)} com itens, {len(txt) // 1_000_000} MB", flush=True)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "dados")
