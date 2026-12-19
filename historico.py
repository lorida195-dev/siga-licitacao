"""Histórico de licitações (editais já encerrados) para pesquisa de preços e concorrentes.

1) Editais: PNCP, contratações publicadas nos últimos N dias nas UFs prioritárias, classificadas
   com o mesmo perfil do radar. Na primeira vez varre o ano todo; depois só os dias novos.
   Saída: resultados/historico.json  {atualizado, itens:[...]}
2) Itens e vencedores: para os editais encerrados, itens do PNCP e o resultado de cada item
   (fornecedor, quantidade e valor homologado). Saída: resultados/historico_itens.json
   {id: [[n, descricao, qtd, un, v_estimado, fornecedor, cnpj, v_homologado], ...]}
   Alguns por execução, os mais recentes primeiro.

Uso: python3 historico.py [--dias 365] [--max-resultados 500] [--sem-resultados]
"""
import json
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import radar

RES = radar.RESULTADOS
HIST = RES / "historico.json"  # antigo (um arquivo só)
HIST_ITENS = RES / "historico_itens.json"
ESTADO_ANTIGO = radar.RAIZ / "estado" / "historico.json"


def estado_arq(uf):
    return radar.RAIZ / "estado" / f"historico_{uf}.json"


def ler_estado(uf):
    for f in (estado_arq(uf), ESTADO_ANTIGO):
        if f.exists():
            e = {k: v for k, v in json.loads(f.read_text()).items() if k.startswith(uf + "-")}
            if e:
                return e
    return {}
MODS = [6, 8, 4, 7, 5]  # pregão eletr., dispensa, concorrência eletr., pregão presencial, concorrência presencial


def arg(argv, nome, padrao):
    return type(padrao)(argv[argv.index(nome) + 1]) if nome in argv else padrao


def varrer_publicadas(ini, fim, uf, mod):
    """Contratações publicadas entre ini e fim (datas) numa UF e modalidade."""
    saida, pagina, total = [], 1, 1
    while pagina <= total and pagina <= 600:
        qs = urllib.parse.urlencode({"dataInicial": ini.strftime("%Y%m%d"), "dataFinal": fim.strftime("%Y%m%d"),
                                     "codigoModalidadeContratacao": mod, "uf": uf, "pagina": pagina, "tamanhoPagina": 50})
        js = radar.http_json(f"https://pncp.gov.br/api/consulta/v1/contratacoes/publicacao?{qs}", tentativas=5)
        time.sleep(0.3)
        if not js:
            break
        total = js.get("totalPaginas") or 1
        for it in js.get("data") or []:
            org = it.get("orgaoEntidade") or {}
            uni = it.get("unidadeOrgao") or {}
            cnpj, ano, seq = org.get("cnpj"), it.get("anoCompra"), it.get("sequencialCompra")
            saida.append({
                "id": "PNCP-" + (it.get("numeroControlePNCP") or f"{cnpj}-{ano}-{seq}"),
                "fonte": "PNCP",
                "objeto": (it.get("objetoCompra") or "").strip(),
                "orgao": org.get("razaoSocial") or uni.get("nomeUnidade") or "",
                "uf": uni.get("ufSigla") or uf,
                "municipio": uni.get("municipioNome") or "",
                "uasg": str(uni.get("codigoUnidade") or ""),
                "modalidade": it.get("modalidadeNome") or radar.MODALIDADES_PNCP.get(mod, str(mod)),
                "numero": f'{it.get("numeroCompra") or ""}/{ano or ""}',
                "valor": float(it.get("valorTotalEstimado") or 0),
                "homologado": float(it.get("valorTotalHomologado") or 0),
                "abertura": (it.get("dataAberturaProposta") or "")[:10],
                "encerramento": (it.get("dataEncerramentoProposta") or "")[:16].replace("T", " "),
                "publicado": (it.get("dataPublicacaoPncp") or "")[:10],
                "situacao": it.get("situacaoCompraNome") or "",
                "link": f"https://pncp.gov.br/app/editais/{cnpj}/{ano}/{seq}" if cnpj and ano and seq else (it.get("linkSistemaOrigem") or ""),
            })
        pagina += 1
    return saida


def arq_uf(uf):
    return RES / f"historico_{uf}.json"


def ler_uf(uf):
    try:
        return {i["id"]: i for i in json.loads(arq_uf(uf).read_text(encoding="utf-8"))["itens"]}
    except Exception:
        return {}


def gravar_uf(uf, atual, inicio_min):
    limite = inicio_min.isoformat()
    itens = [i for i in atual.values() if (i.get("publicado") or "9999") >= limite]
    itens.sort(key=lambda i: i.get("encerramento") or i.get("abertura") or i.get("publicado") or "", reverse=True)
    arq_uf(uf).write_text(json.dumps({"atualizado": datetime.now(radar.FUSO).isoformat(timespec="minutes"), "itens": itens},
                                     ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return itens


def assinatura(perfil):
    import hashlib
    return hashlib.md5(json.dumps([perfil.get("grupos"), perfil.get("palavras_excluir")], sort_keys=True).encode()).hexdigest()[:10]


def buscar_editais(perfil, cls, dias, hoje, ufs):
    """Grava depois de cada modalidade, para não perder o trabalho se o tempo acabar.
    Se as palavras do perfil mudaram, varre o ano de novo (uma vez) para incluir o que antes ficava de fora."""
    sig = assinatura(perfil)
    estado_arq("XX").parent.mkdir(exist_ok=True)
    inicio_min = hoje - timedelta(days=dias)
    for uf in ufs:
        atual = ler_uf(uf)
        for mod in MODS:
            estado = ler_estado(uf)
            chave = f"{uf}-{mod}"
            # estado guarda até onde já varreu; continua dali (3 dias de folga)
            mesmo_perfil = estado.get(f"{uf}-perfil") == sig
            desde = datetime.strptime(estado[chave], "%Y-%m-%d").date() - timedelta(days=3) if chave in estado and mesmo_perfil else inicio_min
            desde = max(desde, inicio_min)
            t0, n, d = time.time(), 0, desde
            while d <= hoje:
                ate = min(d + timedelta(days=14), hoje)
                for it in varrer_publicadas(d, ate, uf, mod):
                    c = cls.classificar(it["objeto"])
                    if not c:
                        continue
                    it.update(compat=c["compat"], grupos=c["grupos"], tipo=radar.tipo_objeto(it["objeto"]))
                    it["objeto"] = it["objeto"][:600]
                    atual[it["id"]] = it
                    n += 1
                d = ate + timedelta(days=1)
                # salva o progresso a cada janela de 15 dias
                gravar_uf(uf, atual, inicio_min)
                estado = ler_estado(uf)
                estado[chave] = (d - timedelta(days=1)).isoformat()
                estado_arq(uf).write_text(json.dumps(estado, indent=0, sort_keys=True))
            estado = ler_estado(uf)
            estado[chave] = hoje.isoformat()
            estado_arq(uf).write_text(json.dumps(estado, indent=0, sort_keys=True))
            print(f"  histórico {uf} mod {mod}: {n} no perfil desde {desde} em {time.time() - t0:.0f}s", flush=True)
        itens = gravar_uf(uf, atual, inicio_min)
        estado = ler_estado(uf)
        estado[f"{uf}-perfil"] = sig
        estado_arq(uf).write_text(json.dumps(estado, indent=0, sort_keys=True))
        print(f"Histórico {uf}: {len(itens)} editais", flush=True)


def todos_editais():
    itens = []
    for f in sorted(RES.glob("historico_??.json")):
        itens += json.loads(f.read_text(encoding="utf-8"))["itens"]
    return itens


def resultados_de(item):
    """Itens e vencedores de um edital do PNCP."""
    try:
        cnpj, resto = item["id"][5:].split("-1-")
        seq, ano = resto.split("/")
    except ValueError:
        return item["id"], None
    base = f"https://pncp.gov.br/api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{int(seq)}/itens"
    linhas, pagina = [], 1
    while pagina <= 20:
        js = radar.http_json(f"{base}?pagina={pagina}&tamanhoPagina=500", tentativas=3)
        if not js:
            break
        lista = js if isinstance(js, list) else js.get("data") or []
        for it in lista:
            n = it.get("numeroItem")
            linha = [n, (it.get("descricao") or "")[:300], it.get("quantidade"), it.get("unidadeMedida") or "",
                     it.get("valorUnitarioEstimado"), "", "", None]
            if it.get("temResultado"):
                rs = radar.http_json(f"{base}/{n}/resultados", tentativas=3) or []
                if isinstance(rs, dict):
                    rs = rs.get("data") or []
                if rs:
                    r = rs[0]
                    linha[5] = (r.get("nomeRazaoSocialFornecedor") or "")[:120]
                    linha[6] = r.get("niFornecedor") or ""
                    linha[7] = r.get("valorUnitarioHomologado")
            linhas.append(linha)
        if len(lista) < 500:
            break
        pagina += 1
    return item["id"], linhas


def buscar_resultados(itens, hoje, maximo):
    try:
        cache = json.loads(HIST_ITENS.read_text(encoding="utf-8"))
    except Exception:
        cache = {}
    ids = {i["id"] for i in itens}
    cache = {k: v for k, v in cache.items() if k in ids}
    h = hoje.isoformat()
    # encerrados e ainda sem itens, ou com itens mas sem nenhum vencedor e encerrados há menos de 60 dias
    recente = (hoje - timedelta(days=60)).isoformat()
    fila = []
    for i in itens:
        enc = (i.get("encerramento") or i.get("abertura") or i.get("publicado") or "")[:10]
        if not enc or enc >= h:
            continue
        if i["id"] not in cache:
            fila.append(i)
        elif enc >= recente and not any(l[5] for l in cache[i["id"]]):
            fila.append(i)
    fila.sort(key=lambda i: (0 if i.get("compat") == "direta" else 1, -(int((i.get("encerramento") or i.get("publicado") or "0000")[:10].replace("-", "") or 0))))
    fila = fila[:maximo]
    t0, ok = time.time(), 0
    with ThreadPoolExecutor(max_workers=2) as ex:
        for ident, linhas in ex.map(resultados_de, fila):
            if linhas is not None:
                cache[ident] = linhas
                ok += 1
    HIST_ITENS.write_text(json.dumps(cache, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    com_venc = sum(1 for v in cache.values() if any(l[5] for l in v))
    print(f"Resultados: {ok} editais consultados em {time.time() - t0:.0f}s; {len(cache)} com itens, {com_venc} com vencedor", flush=True)


def main(argv):
    hoje = datetime.now(radar.FUSO).date()
    perfil = json.loads(radar.PERFIL.read_text(encoding="utf-8"))
    cls = radar.Classificador(perfil)
    ufs = [arg(argv, "--uf", "")] if "--uf" in argv else (perfil.get("ufs_prioritarias") or ["SC", "PR", "RS"])
    if "--sem-editais" not in argv:
        print("Histórico de editais (PNCP)…", flush=True)
        buscar_editais(perfil, cls, arg(argv, "--dias", 365), hoje, ufs)
    if "--sem-resultados" not in argv:
        buscar_resultados(todos_editais(), hoje, arg(argv, "--max-resultados", 500))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
