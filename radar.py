#!/usr/bin/env python3
"""Robô diário de licitações: busca editais novos no PNCP e no TCE-RS (LicitaCon),
filtra pelo perfil em config/perfil.json e envia um resumo por e-mail.

Variáveis de ambiente (segredos do GitHub):
  EMAIL_DESTINO        para quem mandar (pode ter vários, separados por vírgula)
  GMAIL_USUARIO        conta Gmail que envia
  GMAIL_SENHA_APP      senha de app do Gmail (não é a senha normal)
Sem os dados do Gmail, o resumo vira uma issue no repositório (o GitHub avisa por e-mail).

Uso: python3 radar.py [--sem-envio] [--sem-pncp] [--sem-tce] [--tce-csv caminho] [--tce-itens caminho] [--sem-itens] [--sem-domsc]
"""
import csv
import io
import json
import zlib
import os
import re
import smtplib
import ssl
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
PERFIL = RAIZ / "config" / "perfil.json"
VISTOS = RAIZ / "estado" / "vistos.json"
RESULTADOS = RAIZ / "resultados"
FUSO = timezone(timedelta(hours=-3))  # Brasília
UA = {"User-Agent": "radar-licitacoes/1.0", "Accept": "application/json"}

MODALIDADES_PNCP = {
    1: "Leilão eletrônico", 2: "Diálogo competitivo", 3: "Concurso", 4: "Concorrência eletrônica",
    5: "Concorrência presencial", 6: "Pregão eletrônico", 7: "Pregão presencial", 8: "Dispensa",
    9: "Inexigibilidade", 10: "Manifestação de interesse", 11: "Pré-qualificação", 12: "Credenciamento",
    13: "Leilão presencial",
}
MODALIDADES_TCE = {
    "PRE": "Pregão eletrônico", "PRP": "Pregão presencial", "PCE": "Pregão eletrônico", "PCP": "Pregão presencial",
    "CCE": "Concorrência eletrônica", "CCP": "Concorrência presencial", "CNC": "Concorrência", "CNV": "Convite",
    "TMP": "Tomada de preços", "ESE": "Licitação eletrônica (13.303)", "EST": "Licitação presencial (13.303)",
    "PDE": "Dispensa eletrônica", "RDC": "RDC presencial", "RDE": "RDC eletrônico", "CHP": "Chamamento público",
}

# ---------------------------------------------------------------------------
# Texto e classificação
# ---------------------------------------------------------------------------

def normalizar(txt):
    txt = unicodedata.normalize("NFD", str(txt or "").lower())
    return "".join(c for c in txt if unicodedata.category(c) != "Mn")


def regex_termo(termo):
    t = re.escape(normalizar(termo))
    return re.compile(rf"(?<![a-z0-9]){t}s?(?![a-z0-9])")


class Classificador:
    def __init__(self, perfil):
        self.grupos = [
            (g["nome"], g.get("compatibilidade", "analisar"), [(t, regex_termo(t)) for t in g["termos"]])
            for g in perfil["grupos"]
        ]
        self.excluir = [regex_termo(p) for p in perfil.get("palavras_excluir", [])]

    def classificar(self, objeto):
        obj = normalizar(objeto)
        if any(r.search(obj) for r in self.excluir):
            return None
        grupos, termos, compat = [], [], None
        for nome, nivel, regs in self.grupos:
            achados = [t for t, r in regs if r.search(obj)]
            if achados:
                grupos.append(nome)
                termos.extend(achados[:4])
                if nivel == "direta" or compat is None:
                    compat = "direta" if nivel == "direta" else (compat or "analisar")
        if not grupos:
            return None
        return {"compat": compat, "grupos": grupos, "termos": termos}


SERVICO = re.compile(r"(?<![a-z])(prestacao de servico|servicos? de|contratacao de empresa (especializada )?(para|em) (a )?(prestacao|execucao|realizacao|manutencao|servico)|locacao|manutencao|execucao de|organizacao de evento|consultoria|desenvolvimento de)")
MATERIAL = re.compile(r"(?<![a-z])(aquisicao|aquisicoes|fornecimento|compra|registro de precos para (futura e eventual )?aquisicao|material|materiais|generos|produtos?)(?![a-z])")


def tipo_objeto(objeto):
    o = normalizar(objeto)
    s, m = SERVICO.search(o), MATERIAL.search(o)
    if s and (not m or s.start() < m.start()):
        return "servico"
    if m:
        return "material"
    return "servico" if "servico" in o else "material"


def faixa_valor(v):
    if not v:
        return "Sem valor informado"
    if v <= 50_000:
        return "Até R$ 50 mil"
    if v <= 250_000:
        return "R$ 50 mil a R$ 250 mil"
    return "Acima de R$ 250 mil"


# ---------------------------------------------------------------------------
# Fontes
# ---------------------------------------------------------------------------

def http_json(url, tentativas=3, timeout=30):
    for t in range(1, tentativas + 1):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if r.status == 204:
                    return None
                corpo = r.read().decode("utf-8", "replace")
                if not corpo.strip():
                    return None
                return json.loads(corpo)
        except urllib.error.HTTPError as e:
            if e.code == 204:
                return None
            if e.code in (400, 404, 422):
                print(f"  aviso: HTTP {e.code} em {url}")
                return None
            erro = f"HTTP {e.code}"
            if e.code == 429 and t < tentativas:  # PNCP limitando: espera mais
                time.sleep(20 * t)
                continue
        except Exception as e:  # rede, timeout, JSON
            erro = str(e)
        if t == tentativas:
            print(f"  falhou após {t} tentativas: {erro} ({url})")
            return None
        time.sleep(2 * t)


def buscar_pncp(perfil, hoje):
    """PNCP, API oficial de consulta, de dois jeitos:
    1) contratações publicadas na janela de dias (todas as UFs do perfil);
    2) contratações com propostas ainda abertas nas UFs prioritárias (pega editais publicados antes da janela)."""
    ini = (hoje - timedelta(days=max(1, perfil.get("dias_janela", 2)) - 1)).strftime("%Y%m%d")
    fim = hoje.strftime("%Y%m%d")
    ate = (hoje + timedelta(days=90)).strftime("%Y%m%d")
    def varrer(rotulo, base, params):
        saida, pagina, total_pag, n, t0 = [], 1, 1, 0, time.time()
        while pagina <= total_pag and pagina <= 400:
            qs = urllib.parse.urlencode({**params, "pagina": pagina, "tamanhoPagina": 50})
            js = http_json(f"{base}?{qs}", tentativas=5)
            time.sleep(0.4)
            if not js:
                break
            total_pag = js.get("totalPaginas") or 1
            for it in js.get("data") or []:
                n += 1
                org = it.get("orgaoEntidade") or {}
                uni = it.get("unidadeOrgao") or {}
                cnpj, ano, seq = org.get("cnpj"), it.get("anoCompra"), it.get("sequencialCompra")
                link = f"https://pncp.gov.br/app/editais/{cnpj}/{ano}/{seq}" if cnpj and ano and seq else (it.get("linkSistemaOrigem") or "https://pncp.gov.br/app/editais")
                mod = params.get("codigoModalidadeContratacao")
                saida.append({
                    "id": "PNCP-" + (it.get("numeroControlePNCP") or f"{cnpj}-{ano}-{seq}"),
                    "fonte": "PNCP",
                    "objeto": (it.get("objetoCompra") or "").strip(),
                    "orgao": org.get("razaoSocial") or uni.get("nomeUnidade") or "",
                    "uf": uni.get("ufSigla") or "",
                    "municipio": uni.get("municipioNome") or "",
                    "uasg": str(uni.get("codigoUnidade") or ""),
                    "unidade": (uni.get("nomeUnidade") or "").strip(),
                    "modalidade": it.get("modalidadeNome") or MODALIDADES_PNCP.get(mod, str(mod)),
                    "numero": f'{it.get("numeroCompra") or ""}/{ano or ""}',
                    "valor": float(it.get("valorTotalEstimado") or 0),
                    "abertura": (it.get("dataAberturaProposta") or "")[:10],
                    "encerramento": (it.get("dataEncerramentoProposta") or "")[:16].replace("T", " "),
                    "situacao": it.get("situacaoCompraNome") or "",
                    "link": link,
                    "sistema": it.get("linkSistemaOrigem") or "",
                })
            pagina += 1
        print(f"  PNCP {rotulo}: {n} registros em {time.time() - t0:.0f}s", flush=True)
        return saida
    tarefas = []
    for mod in perfil.get("modalidades_pncp", [6, 8]):
        tarefas.append((f"publicadas mod {mod}", "https://pncp.gov.br/api/consulta/v1/contratacoes/publicacao",
                        {"dataInicial": ini, "dataFinal": fim, "codigoModalidadeContratacao": mod}))
        for uf in perfil.get("ufs_prioritarias") or []:
            tarefas.append((f"abertas {uf} mod {mod}", "https://pncp.gov.br/api/consulta/v1/contratacoes/proposta",
                            {"dataFinal": ate, "codigoModalidadeContratacao": mod, "uf": uf}))
    # uma consulta por vez: em paralelo o PNCP devolve 429 (muitas requisições)
    saida = [i for t in tarefas for i in varrer(*t)]
    return saida



def buscar_itens_tce(abertos, caminho, csv_itens):
    """Itens dos editais do TCE-RS a partir do item.csv do mesmo zip do LicitaCon. Junta em resultados/itens.json."""
    p = Path(csv_itens)
    if not p.exists():
        print("Itens do TCE-RS: item.csv não veio hoje", flush=True)
        return
    try:
        cache = json.loads(caminho.read_text(encoding="utf-8"))
    except Exception:
        cache = {}
    alvo = {a["id"] for a in abertos if a.get("fonte") == "TCE-RS"}
    if not alvo:
        return
    csv.field_size_limit(10_000_000)
    bruto = p.read_bytes()
    texto = None
    for enc in ("utf-8-sig", "latin-1"):
        try:
            texto = bruto.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    del bruto
    sep = ";" if texto[:5000].count(";") > texto[:5000].count(",") else ","
    leitor = csv.DictReader(io.StringIO(texto), delimiter=sep)
    cols = leitor.fieldnames or []
    print(f"Itens do TCE-RS: colunas {cols[:30]}", flush=True)
    def pega(l, *nomes):
        for n in nomes:
            v = l.get(n)
            if v not in (None, ""):
                return v.strip()
        return ""
    def num(v):
        try:
            return float(v.replace(",", "."))
        except Exception:
            return None
    novos, lidas = {}, 0
    for l in leitor:
        lidas += 1
        ident = f'TCERS-{l.get("CD_ORGAO")}-{l.get("NR_LICITACAO")}-{l.get("ANO_LICITACAO")}-{l.get("CD_TIPO_MODALIDADE")}'
        if ident not in alvo:
            continue
        lote = pega(l, "NR_LOTE")
        n = pega(l, "NR_ITEM", "NR_ITEM_ORIGINAL")
        novos.setdefault(ident, []).append({
            "n": (f"{lote}.{n}" if lote and lote not in ("0", "1") else n) or len(novos.get(ident, [])) + 1,
            "d": pega(l, "DS_ITEM", "DS_ITEM_LOTE", "DS_OBJETO")[:700],
            "q": num(pega(l, "QT_ITENS", "QT_ITEM", "QT_ESTIMADA")),
            "u": pega(l, "SG_UNIDADE_MEDIDA", "DS_UNIDADE_MEDIDA", "NM_UNIDADE_MEDIDA"),
            "v": num(pega(l, "VL_UNITARIO_ESTIMADO", "VL_ITEM_UNITARIO_ESTIMADO", "VL_UNITARIO")),
            "t": num(pega(l, "VL_TOTAL_ESTIMADO", "VL_ITEM_TOTAL_ESTIMADO", "VL_TOTAL")),
        })
    for k, v in novos.items():
        cache[k] = v[:1500]
    caminho.write_text(json.dumps(cache, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Itens do TCE-RS: {lidas} linhas lidas, {len(novos)} de {len(alvo)} editais com itens", flush=True)

def buscar_itens_pncp(abertos, caminho):
    """Itens de cada edital PNCP da lista do app (API /pncp/v1/orgaos/{cnpj}/compras/{ano}/{seq}/itens).
    Guarda em resultados/itens.json; editais já baixados não são buscados de novo."""
    try:
        cache = json.loads(caminho.read_text(encoding="utf-8"))
    except Exception:
        cache = {}
    ids = {a["id"] for a in abertos}
    cache = {k: v for k, v in cache.items() if k in ids and v}
    faltam = []
    for a in abertos:
        m = re.search(r"/editais/(\d{14})/(\d{4})/(\d+)", a.get("link") or "")
        if a.get("fonte") == "PNCP" and m and a["id"] not in cache:
            faltam.append((a["id"], m.groups()))
    def um(par):
        ident, (cnpj, ano, seq) = par
        lista, pagina = [], 1
        while pagina <= 10:
            js = http_json(f"https://pncp.gov.br/api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{seq}/itens?pagina={pagina}&tamanhoPagina=500", tentativas=2)
            if not js or not isinstance(js, list):
                break
            for it in js:
                lista.append({
                    "n": it.get("numeroItem"),
                    "d": (it.get("descricao") or "").strip()[:700],
                    "q": it.get("quantidade"),
                    "u": it.get("unidadeMedida") or "",
                    "v": it.get("valorUnitarioEstimado"),
                    "t": it.get("valorTotal"),
                })
            if len(js) < 500:
                break
            pagina += 1
        return ident, lista
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=4) as ex:
        for ident, lista in ex.map(um, faltam):
            if lista:
                cache[ident] = lista
    caminho.write_text(json.dumps(cache, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Itens do PNCP: {len(faltam)} editais consultados em {time.time() - t0:.0f}s, {len(cache)} com itens", flush=True)


def buscar_docs_pncp(abertos, caminho):
    """Lista de documentos (edital, anexos, termo de referência) de cada edital PNCP da lista do app.
    API /pncp/v1/orgaos/{cnpj}/compras/{ano}/{seq}/arquivos. Grava resultados/docs.json.
    Editais que já têm documentos guardados não são consultados de novo (o PNCP às vezes fica lento)."""
    try:
        antigo = json.loads(caminho.read_text(encoding="utf-8"))
    except Exception:
        antigo = {}
    alvos = []
    for a in abertos:
        m = re.search(r"/editais/(\d{14})/(\d{4})/(\d+)", a.get("link") or "")
        if a.get("fonte") == "PNCP" and m and not antigo.get(a["id"]):
            alvos.append((a["id"], m.groups()))
    def um(par):
        ident, (cnpj, ano, seq) = par
        js = http_json(f"https://pncp.gov.br/api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{seq}/arquivos", tentativas=2)
        lista = []
        for d in js if isinstance(js, list) else []:
            if d.get("statusAtivo") is False:
                continue
            url = d.get("url") or d.get("uri") or ""
            if not url.startswith("https://"):
                n = d.get("sequencialDocumento")
                url = f"https://pncp.gov.br/pncp-api/v1/orgaos/{cnpj}/compras/{ano}/{seq}/arquivos/{n}" if n else ""
            if url:
                lista.append({"t": (d.get("titulo") or "").strip()[:200], "tipo": d.get("tipoDocumentoNome") or d.get("tipoDocumentoDescricao") or "", "url": url})
        return ident, lista
    t0 = time.time()
    docs = {a["id"]: antigo[a["id"]] for a in abertos if antigo.get(a["id"])}
    docs.update({a["id"]: [{"t": "Publicação no DOM/SC", "tipo": "Aviso", "url": a["pdf"]}] for a in abertos if (a.get("pdf") or "").startswith("https://")})
    with ThreadPoolExecutor(max_workers=4) as ex:
        for ident, lista in ex.map(um, alvos):
            if lista:
                docs[ident] = lista
    caminho.write_text(json.dumps(docs, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Documentos do PNCP: {len(alvos)} editais consultados em {time.time() - t0:.0f}s, {len(docs)} com documentos", flush=True)


def sid_texto(ident):
    return re.sub(r"[^A-Za-z0-9_-]", "_", ident)


def extrair_textos(abertos, docs_p, pasta, perfil):
    """Baixa o PDF principal de cada edital (PNCP/DOM-SC) e guarda o texto em resultados/textos/<id>.txt,
    para o app abrir a "Leitura do edital" sem o usuário baixar nada. Usa pdftotext (poppler-utils).
    (O app só serve arquivos .txt, por isso o texto fica sem compressão.)"""
    import gzip, shutil, subprocess, tempfile
    if not shutil.which("pdftotext"):
        print("Textos dos editais: pdftotext não instalado", flush=True)
        return
    try:
        docs = json.loads(docs_p.read_text(encoding="utf-8"))
    except Exception:
        return
    pri = set(perfil.get("ufs_prioritarias") or ["SC", "PR", "RS"])
    alvo = {}
    for a in abertos:
        lista = docs.get(a["id"]) or []
        if not lista or not (a.get("uf") in pri or a.get("compat") == "direta"):
            continue
        def peso(d):
            t = (d.get("tipo", "") + " " + d.get("t", "")).lower()
            if re.search(r"\.(zip|rar|7z)$", d.get("url", "").lower()) or re.search(r"\.(zip|rar|7z)\b", t):
                return 9
            return 0 if "edital" in t else 1 if "termo de refer" in t else 2
        lista = sorted(lista, key=peso)
        if peso(lista[0]) < 9:
            alvo[sid_texto(a["id"])] = lista[0]["url"]
    pasta.mkdir(parents=True, exist_ok=True)
    for f in pasta.glob("*.txt.gz"):  # formato antigo
        f.unlink()
    vivos = {sid_texto(a["id"]) for a in abertos}
    for f in pasta.glob("*.txt"):  # apaga só o texto de edital que saiu da lista (não o que ficou sem docs hoje)
        if f.name[:-4] not in vivos:
            f.unlink()
    faltam = [(k, u) for k, u in alvo.items() if not (pasta / f"{k}.txt").exists()]
    def um(par):
        k, url = par
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA["User-Agent"]})
            with urllib.request.urlopen(req, timeout=60) as r:
                bruto = r.read(40_000_000)
            if not bruto.startswith(b"%PDF"):
                return k, False
            with tempfile.TemporaryDirectory() as d:
                pdf = Path(d) / "e.pdf"
                pdf.write_bytes(bruto)
                out = subprocess.run(["pdftotext", "-enc", "UTF-8", str(pdf), "-"], capture_output=True, timeout=120)
            txt = out.stdout.decode("utf-8", "replace")
            txt = re.sub(r"[ \t]+\n", "\n", txt)
            txt = re.sub(r"\n{3,}", "\n\n", txt).strip()
            if len(txt) < 200:
                return k, False
            (pasta / f"{k}.txt").write_text(txt[:400_000], encoding="utf-8")
            return k, True
        except Exception:
            return k, False
    t0 = time.time()
    ok = 0
    with ThreadPoolExecutor(max_workers=4) as ex:
        for _, feito in ex.map(um, faltam[:250]):
            ok += feito
    total = len(list(pasta.glob("*.txt")))
    print(f"Textos dos editais: {len(faltam)} novos tentados, {ok} extraídos em {time.time() - t0:.0f}s; {total} disponíveis", flush=True)


N_PACOTES = 64


def pacote_de(sid):
    """Em qual pacote fica o texto (o app calcula igual: crc32 do id % 64)."""
    return f"{zlib.crc32(sid.encode('utf-8')) % N_PACOTES:02d}"


MAX_TEXTO_APP = 120_000


def empacotar_textos(pasta, destino):
    """Junta os .txt em 64 arquivos JSON {id: texto}: o artifact aceita no máximo 512 arquivos."""
    destino.mkdir(parents=True, exist_ok=True)
    pacotes = {f"{i:02d}": {} for i in range(N_PACOTES)}
    for f in sorted(pasta.glob("*.txt")):
        t = re.sub(r"[ \t]+", " ", f.read_text(encoding="utf-8", errors="replace"))
        if len(t) > MAX_TEXTO_APP:  # o artifact guarda no máximo 256 MiB; a análise com Claude usa só os primeiros 120 mil
            t = t[:MAX_TEXTO_APP] + "\n\n[... texto cortado no app; o edital completo está no link do portal]"
        pacotes[pacote_de(f.stem)][f.stem] = t
    for nome, conteudo in pacotes.items():
        (destino / f"{nome}.json").write_text(json.dumps(conteudo, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Textos empacotados em {N_PACOTES} arquivos", flush=True)


DOMSC_API = "https://dados.ciga.sc.gov.br/api/3/action/"
DOMSC_CATEGORIAS = {"Licitações", "Edital", "Chamadas Públicas"}
MESES_RE = r"(\d{1,2})[/.](\d{1,2})[/.](\d{4})"


def _texto_html(h):
    import html as _html
    t = re.sub(r"<(script|style|head)[^>]*>.*?</\1>", " ", h or "", flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    t = _html.unescape(t).replace("\x00", " ")
    return re.sub(r"\s+", " ", t).strip()


def _data_sessao(t):
    """Procura a data da sessão/abertura/recebimento das propostas no texto do aviso."""
    for m in re.finditer(r"(abertura|sess[aã]o|recebimento|propostas?|disputa|credenciamento)[^.]{0,120}?" + MESES_RE, t, flags=re.I):
        d, mth, a = int(m.group(2)), int(m.group(3)), int(m.group(4))
        try:
            return date(a, mth, d).isoformat()
        except ValueError:
            continue
    return ""


def buscar_domsc(perfil, hoje):
    """Avisos de licitação das prefeituras de SC no DOM/SC (dados abertos do consórcio CIGA)."""
    dias = max(1, perfil.get("dias_janela", 2))
    datas = {(hoje - timedelta(days=i)).strftime("%Y_%m_%d") for i in range(dias)}
    pacotes = {f"domsc-publicacoes-de-{(hoje - timedelta(days=i)).strftime('%m-%Y')}" for i in range(dias)}
    saida, t0 = [], time.time()
    for pac in sorted(pacotes):
        js = http_json(DOMSC_API + "package_show?id=" + pac, timeout=60)
        if not js or not js.get("success"):
            print(f"  DOM/SC: pacote {pac} indisponível")
            continue
        for res in js["result"].get("resources", []):
            url = res.get("url") or ""
            m = re.search(r"publicacoes_(\d{4}_\d{2}_\d{2})_", url)
            if not m or m.group(1) not in datas:
                continue
            try:
                req = urllib.request.Request(url, headers=UA)
                with urllib.request.urlopen(req, timeout=180) as r:
                    z = zipfile.ZipFile(io.BytesIO(r.read()))
            except Exception as e:
                print(f"  DOM/SC: falhou {url}: {e}")
                continue
            for nome in z.namelist():
                try:
                    pubs = json.loads(z.read(nome).decode("utf-8", "replace")).get("autopublicacoes", [])
                except Exception:
                    continue
                for x in pubs:
                    if x.get("categoria") not in DOMSC_CATEGORIAS:
                        continue
                    tit = (x.get("titulo") or "").strip()
                    if re.search(r"\b(homologa|adjudica|resultado|revoga|anula|deserta|fracassad|ratifica|extrato|contrato|recurso|impugna|esclarecimento|julgamento|suspens)", tit, flags=re.I):
                        continue
                    txt = _texto_html(x.get("texto"))
                    mo = re.search(r"objeto[^:]{0,40}:?\s*(.{20,400}?)(?:\.\s|;|$)", txt, flags=re.I)
                    objeto = (mo.group(1) if mo else txt[:400]).strip()
                    mod = ""
                    for k in ("Pregão Eletrônico", "Pregão Presencial", "Concorrência", "Dispensa", "Inexigibilidade", "Chamamento", "Tomada de Preços", "Credenciamento", "Leilão"):
                        if normalizar(k) in normalizar(tit):
                            mod = k
                            break
                    num = re.search(r"n[º°o.]*\s*(\d+\s*/\s*\d{4})", tit, flags=re.I)
                    val = re.search(r"R\$\s*([\d.]+,\d{2})", txt)
                    valor = float(val.group(1).replace(".", "").replace(",", ".")) if val else 0.0
                    sessao = _data_sessao(txt)
                    saida.append({
                        "id": f"DOMSC-{x.get('codigo')}",
                        "fonte": "DOM/SC",
                        "objeto": f"{tit} — {objeto}"[:600],
                        "orgao": x.get("entidade") or "",
                        "uf": "SC",
                        "municipio": x.get("municipio") or "",
                        "modalidade": mod or (x.get("categoria") or ""),
                        "numero": num.group(1).replace(" ", "") if num else "",
                        "valor": valor,
                        "abertura": sessao,
                        "encerramento": sessao,
                        "publicado": (x.get("data") or "")[:10],
                        "situacao": "",
                        "link": x.get("link") or "https://diariomunicipal.sc.gov.br/",
                        "pdf": x.get("url") or "",
                        "sistema": "",
                    })
    print(f"  DOM/SC: {len(saida)} avisos de licitação em {time.time() - t0:.0f}s", flush=True)
    return saida


def abrir_csv_tce(origem):
    """Aceita o caminho de um .csv ou baixa o .zip do ano no portal de dados abertos do TCE-RS."""
    if origem:
        dados = Path(origem).read_bytes()
    else:
        ano = date.today().year
        url = f"https://dados.tce.rs.gov.br/dados/licitacon/licitacao/ano/{ano}.csv.zip"
        print(f"  baixando {url}", flush=True)
        req = urllib.request.Request(url, headers={"User-Agent": UA["User-Agent"]})
        for t in range(1, 4):
            try:
                with urllib.request.urlopen(req, timeout=300) as r:
                    bruto = r.read()
                break
            except Exception as e:
                if t == 3:
                    raise
                print(f"  tentativa {t} falhou: {e}")
                time.sleep(10 * t)
        with zipfile.ZipFile(io.BytesIO(bruto)) as z:
            nome = next(n for n in z.namelist() if n.lower().endswith("licitacao.csv"))
            dados = z.read(nome)
    for enc in ("utf-8-sig", "latin-1"):
        try:
            return dados.decode(enc)
        except UnicodeDecodeError:
            continue
    return dados.decode("latin-1", "replace")


def municipio_do_orgao(nome):
    m = re.match(r"^(?:PM|CM|PREFEITURA MUNICIPAL|C[AÂ]MARA MUNICIPAL(?: DE VEREADORES)?)\s+DE\s+(.+)$", nome.strip(), re.I)
    if not m:
        return ""
    return " ".join(w if w in ("de", "da", "do", "das", "dos", "e") else w.capitalize() for w in m.group(1).lower().split())


def buscar_tce(hoje, origem=None):
    csv.field_size_limit(10_000_000)
    texto = abrir_csv_tce(origem)
    amostra = texto[:5000]
    sep = ";" if amostra.count(";") > amostra.count(",") else ","
    saida, lidas = [], 0
    for l in csv.DictReader(io.StringIO(texto), delimiter=sep):
        lidas += 1
        mod = l.get("CD_TIPO_MODALIDADE") or ""
        if mod not in MODALIDADES_TCE:
            continue
        if (l.get("CD_TIPO_FASE_ATUAL") or "") != "EPU":  # edital publicado, antes da abertura
            continue
        sigiloso = (l.get("BL_LICITACAO_SIGILOSA") or "N") == "S"  # em geral é orçamento sigiloso; o edital é público
        abertura = (l.get("DT_ABERTURA") or "")[:10]
        if not abertura or abertura < hoje.isoformat():
            continue
        try:
            valor = float((l.get("VL_LICITACAO") or "0").replace(",", "."))
        except ValueError:
            valor = 0.0
        link = (l.get("LINK_LICITACON_CIDADAO") or "").strip()
        saida.append({
            "id": f'TCERS-{l.get("CD_ORGAO")}-{l.get("NR_LICITACAO")}-{l.get("ANO_LICITACAO")}-{mod}',
            "fonte": "TCE-RS",
            "objeto": (l.get("DS_OBJETO") or "").strip(),
            "orgao": (l.get("NM_ORGAO") or "").strip(),
            "uf": "RS",
            "municipio": municipio_do_orgao(l.get("NM_ORGAO") or ""),
            "modalidade": MODALIDADES_TCE.get(mod, mod),
            "numero": f'{l.get("NR_LICITACAO")}/{l.get("ANO_LICITACAO")}',
            "valor": valor,
            "abertura": abertura,
            "encerramento": abertura,
            "situacao": "Edital publicado",
            "link": link if link.startswith("http") else "https://portal.tce.rs.gov.br/aplicprod/f?p=50500:4:::NO:::",
            "sistema": "",
        })
    print(f"  TCE-RS: {lidas} linhas lidas, {len(saida)} com edital publicado e abertura a partir de hoje")
    return saida


# ---------------------------------------------------------------------------
# Filtro pelo perfil
# ---------------------------------------------------------------------------

def filtrar(itens, perfil, cls, hoje):
    ufs = set(perfil.get("ufs") or [])
    vmin = perfil.get("valor_minimo") or 0
    vmax = perfil.get("valor_maximo")
    sem_valor = perfil.get("incluir_sem_valor", True)
    tipo = perfil.get("tipo_objeto", "todos")
    saida = []
    for it in itens:
        if ufs and it["uf"] not in ufs:
            continue
        enc = (it.get("encerramento") or "")[:10]
        if enc and enc < hoje.isoformat():
            continue
        if it["valor"]:
            if it["valor"] < vmin or (vmax is not None and it["valor"] > vmax):
                continue
        elif not sem_valor:
            continue
        c = cls.classificar(it["objeto"])
        if not c:
            continue
        it["tipo"] = tipo_objeto(it["objeto"])
        if tipo != "todos" and it["tipo"] != tipo:
            continue
        it.update(c)
        it["faixa"] = faixa_valor(it["valor"])
        saida.append(it)
    pri = perfil.get("ufs_prioritarias") or []
    ordem_uf = {u: i for i, u in enumerate(pri)}
    saida.sort(key=lambda i: (0 if i["compat"] == "direta" else 1, ordem_uf.get(i["uf"], 99), i.get("encerramento") or "9999", -i["valor"]))
    return saida


# ---------------------------------------------------------------------------
# Saída: e-mail, CSV e histórico
# ---------------------------------------------------------------------------

def brl(v):
    if not v:
        return "—"
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def data_br(d):
    d = (d or "")[:16]
    if len(d) >= 10:
        return f"{d[8:10]}/{d[5:7]}/{d[0:4]}" + (f" {d[11:16]}" if len(d) >= 16 else "")
    return "—"


def resumo(itens):
    r = {"total": len(itens), "direta": 0, "analisar": 0, "material": 0, "servico": 0, "faixas": {}, "fontes": {}, "ufs": {}, "valor": 0.0}
    for i in itens:
        r[i["compat"]] += 1
        r[i["tipo"]] += 1
        r["faixas"][i["faixa"]] = r["faixas"].get(i["faixa"], 0) + 1
        r["fontes"][i["fonte"]] = r["fontes"].get(i["fonte"], 0) + 1
        r["ufs"][i["uf"] or "?"] = r["ufs"].get(i["uf"] or "?", 0) + 1
        r["valor"] += i["valor"]
    return r


def gerar_csv(itens):
    buf = io.StringIO()
    cols = ["fonte", "compat", "grupos", "tipo", "faixa", "uf", "municipio", "orgao", "modalidade", "numero", "objeto", "valor", "abertura", "encerramento", "link"]
    w = csv.writer(buf, delimiter=";")
    w.writerow(cols)
    for i in itens:
        w.writerow([", ".join(i[c]) if isinstance(i.get(c), list) else i.get(c, "") for c in cols])
    return "﻿" + buf.getvalue()


def gerar_html(itens, r, perfil, hoje, limite):
    def bloco(titulo, lista, cor, borda):
        if not lista:
            return ""
        linhas = []
        for i in lista:
            local = " · ".join(x for x in [i["municipio"], i["uf"]] if x)
            linhas.append(
                f'<tr style="background:{cor}"><td style="padding:10px 12px;border-bottom:6px solid #fff;border-left:4px solid {borda};vertical-align:top">'
                f'<a href="{escape(i["link"])}" style="color:#1d2bd8;font-weight:600;text-decoration:none">{escape(i["orgao"] or "Órgão não informado")}</a>'
                f'<div style="color:#555;font-size:13px">{escape(local)} · {escape(i["modalidade"])} {escape(i["numero"])} · {escape(i["fonte"])}</div>'
                f'<div style="margin-top:4px">{escape(i["objeto"][:400])}</div>'
                f'<div style="color:#555;font-size:13px;margin-top:4px">{escape(", ".join(i["grupos"]))} · {"Serviço" if i["tipo"] == "servico" else "Material"}</div></td>'
                f'<td style="padding:10px 12px;border-bottom:6px solid #fff;vertical-align:top;text-align:right;white-space:nowrap">'
                f'<strong>{brl(i["valor"])}</strong><div style="color:#555;font-size:13px">encerra {data_br(i["encerramento"] or i["abertura"])}</div></td></tr>'
            )
        return f'<h3 style="font-family:Georgia,serif;margin:24px 0 8px">{escape(titulo)} ({len(lista)})</h3><table style="width:100%;border-collapse:collapse;font-size:14px">{"".join(linhas)}</table>'

    mostra = itens[:limite]
    diretos = [i for i in mostra if i["compat"] == "direta"]
    analisar = [i for i in mostra if i["compat"] != "direta"]
    faixas = " · ".join(f"{k}: {v}" for k, v in sorted(r["faixas"].items()))
    fontes = " · ".join(f"{k}: {v}" for k, v in r["fontes"].items())
    extra = f'<p style="color:#555">Mostrando {limite} de {len(itens)}. A lista completa está no CSV anexo.</p>' if len(itens) > limite else ""
    return f"""<div style="font-family:Arial,sans-serif;color:#14110f;max-width:760px">
<h2 style="font-family:Georgia,serif;margin:0 0 4px">{escape(perfil.get("nome_perfil", "Radar de licitações"))}: {len(itens)} editais novos</h2>
<p style="color:#555;margin:0 0 16px">{hoje.strftime("%d/%m/%Y")} · {fontes}</p>
<table style="border-collapse:collapse;font-size:14px;margin-bottom:8px"><tr>
<td style="padding:12px 16px;background:#eaf8ef;border-radius:10px"><div style="font-size:26px;font-weight:700">{r["direta"]}</div>compatíveis diretos</td><td style="width:8px"></td>
<td style="padding:12px 16px;background:#fff4e5;border-radius:10px"><div style="font-size:26px;font-weight:700">{r["analisar"]}</div>para analisar</td><td style="width:8px"></td>
<td style="padding:12px 16px;background:#f6ecff;border-radius:10px"><div style="font-size:26px;font-weight:700">{r["material"]}/{r["servico"]}</div>material/serviço</td><td style="width:8px"></td>
<td style="padding:12px 16px;background:#eaf1ff;border-radius:10px"><div style="font-size:26px;font-weight:700">{brl(r["valor"])}</div>valor estimado</td></tr></table>
<p style="color:#555;font-size:13px;background:#e8f7f8;padding:8px 12px;border-radius:8px">{escape(faixas)}</p>
{bloco("Compatíveis diretos", diretos, "#eaf8ef", "#62c4a0")}
{bloco("Para analisar (outros CNAEs)", analisar, "#fff4e5", "#f2bd6e")}
{extra}
<p style="color:#888;font-size:12px;margin-top:24px">Gerado automaticamente. Para mudar palavras, UFs, valores ou exclusões, edite config/perfil.json no repositório.</p></div>"""


def gerar_md(itens, r, hoje):
    ln = [f"# Editais novos em {hoje.strftime('%d/%m/%Y')}: {len(itens)}", "",
          f"Compatíveis diretos: {r['direta']} · Para analisar: {r['analisar']} · Material: {r['material']} · Serviço: {r['servico']}", ""]
    for i in itens[:300]:
        ln.append(f"- **[{i['orgao'] or 'Órgão'}]({i['link']})** ({i['uf']}, {i['modalidade']}, {i['fonte']}) · {brl(i['valor'])} · encerra {data_br(i['encerramento'] or i['abertura'])} · _{', '.join(i['grupos'])}_  ")
        ln.append(f"  {i['objeto'][:300]}")
    if len(itens) > 300:
        ln.append(f"\n…e mais {len(itens) - 300}. Veja o CSV do dia na pasta resultados.")
    return "\n".join(ln)


def enviar_email(assunto, html, csv_txt, nome_csv):
    usuario, senha = os.environ.get("GMAIL_USUARIO"), os.environ.get("GMAIL_SENHA_APP")
    destino = [d.strip() for d in (os.environ.get("EMAIL_DESTINO") or usuario or "").split(",") if d.strip()]
    if not (usuario and senha and destino):
        return False
    msg = MIMEMultipart()
    msg["Subject"], msg["From"], msg["To"] = assunto, usuario, ", ".join(destino)
    msg.attach(MIMEText(html, "html", "utf-8"))
    anexo = MIMEApplication(csv_txt.encode("utf-8"), Name=nome_csv)
    anexo["Content-Disposition"] = f'attachment; filename="{nome_csv}"'
    msg.attach(anexo)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context()) as s:
        s.login(usuario, senha.replace(" ", ""))
        s.sendmail(usuario, destino, msg.as_string())
    print(f"  e-mail enviado para {len(destino)} destinatário(s)")
    return True


def criar_issue(titulo, corpo):
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not (token and repo):
        return False
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/issues",
        data=json.dumps({"title": titulo, "body": corpo[:60000], "labels": ["radar"]}).encode(),
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": UA["User-Agent"]},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        print(f"  issue criada: {json.loads(r.read()).get('html_url')}")
    return True


# ---------------------------------------------------------------------------

def main(argv):
    hoje = datetime.now(FUSO).date()
    perfil = json.loads(PERFIL.read_text(encoding="utf-8"))
    cls = Classificador(perfil)
    vistos = json.loads(VISTOS.read_text()) if VISTOS.exists() else {}
    primeira = not vistos

    brutos = []
    if perfil["fontes"].get("pncp", True) and "--sem-pncp" not in argv:
        print("Consultando PNCP…")
        brutos += buscar_pncp(perfil, hoje)
    if perfil["fontes"].get("tce_rs", True) and "--sem-tce" not in argv:
        print("Consultando TCE-RS…")
        origem = argv[argv.index("--tce-csv") + 1] if "--tce-csv" in argv else None
        try:
            brutos += buscar_tce(hoje, origem)
        except Exception as e:
            print(f"  TCE-RS indisponível hoje: {e}")

    if perfil["fontes"].get("dom_sc", True) and "--sem-domsc" not in argv:
        print("Consultando DOM/SC…")
        try:
            brutos += buscar_domsc(perfil, hoje)
        except Exception as e:
            print(f"  DOM/SC indisponível hoje: {e}")

    unicos = {i["id"]: i for i in brutos}
    filtrados = filtrar(list(unicos.values()), perfil, cls, hoje)
    novos = [i for i in filtrados if i["id"] not in vistos]
    print(f"Total bruto: {len(unicos)} · no perfil: {len(filtrados)} · novos: {len(novos)}")

    r = resumo(novos)
    RESULTADOS.mkdir(exist_ok=True)
    nome_csv = f"editais-{hoje.isoformat()}.csv"
    csv_txt = gerar_csv(novos)
    (RESULTADOS / nome_csv).write_text(csv_txt, encoding="utf-8")
    (RESULTADOS / "ultimo.md").write_text(gerar_md(novos, r, hoje), encoding="utf-8")

    if novos and "--sem-envio" not in argv:
        assunto = f"{len(novos)} editais novos ({r['direta']} compatíveis diretos) · {hoje.strftime('%d/%m')}"
        html = gerar_html(novos, r, perfil, hoje, perfil.get("maximo_no_email", 150))
        enviado = False
        try:
            enviado = enviar_email(assunto, html, csv_txt, nome_csv)
        except Exception as e:
            print(f"  falha no e-mail: {e}")
        if not enviado:
            criar_issue(assunto, gerar_md(novos, r, hoje))
    elif not novos:
        print("Nenhum edital novo no perfil hoje.")

    # Lista acumulada de editais abertos no perfil (o app Radar lê esta lista)
    abertos_p = RESULTADOS / "abertos.json"
    try:
        anteriores = json.loads(abertos_p.read_text(encoding="utf-8")).get("itens", [])
    except Exception:
        anteriores = []
    campos = ["id", "fonte", "objeto", "orgao", "uf", "municipio", "uasg", "unidade", "modalidade", "numero", "valor", "abertura", "encerramento", "link", "compat", "grupos", "tipo", "faixa", "publicado", "pdf"]
    junt = {}
    for a in anteriores:  # reclassifica com o perfil atual (palavras e exclusões podem ter mudado)
        c = cls.classificar(a.get("objeto", ""))
        if c:
            a.update(compat=c["compat"], grupos=c["grupos"])
            junt[a["id"]] = a
    for i in filtrados:
        junt[i["id"]] = {c: (i.get(c)[:600] if c == "objeto" else i.get(c)) for c in campos}
        junt[i["id"]].setdefault("visto", hoje.isoformat())
        if i["id"] in {a["id"] for a in anteriores}:
            junt[i["id"]]["visto"] = next(a.get("visto") for a in anteriores if a["id"] == i["id"]) or hoje.isoformat()
    limite_sem_data = (hoje - timedelta(days=30)).isoformat()
    def vivo(a):
        d = (a.get("encerramento") or a.get("abertura") or "")[:10]
        if d:
            return d >= hoje.isoformat()
        return (a.get("publicado") or a.get("visto") or "9999") >= limite_sem_data
    vivos = [a for a in junt.values() if vivo(a)]
    vivos.sort(key=lambda a: (0 if a.get("compat") == "direta" else 1, a.get("encerramento") or "9999"))
    abertos_p.write_text(json.dumps({"atualizado": datetime.now(FUSO).isoformat(timespec="minutes"), "itens": vivos}, ensure_ascii=False), encoding="utf-8")
    print(f"Editais abertos no perfil (lista do app): {len(vivos)}")
    if "--sem-itens" not in argv:
        buscar_itens_pncp(vivos, RESULTADOS / "itens.json")
        if "--tce-itens" in argv:
            try:
                buscar_itens_tce(vivos, RESULTADOS / "itens.json", argv[argv.index("--tce-itens") + 1])
            except Exception as e:
                print(f"  itens do TCE-RS falharam: {e}")
        buscar_docs_pncp(vivos, RESULTADOS / "docs.json")
        if "--sem-textos" not in argv:
            try:
                extrair_textos(vivos, RESULTADOS / "docs.json", RESULTADOS / "textos", perfil)
            except Exception as e:
                print(f"  textos dos editais falharam: {e}")

    agora = hoje.isoformat()
    for i in filtrados:
        vistos.setdefault(i["id"], agora)
    limite = (hoje - timedelta(days=120)).isoformat()
    vistos = {k: v for k, v in vistos.items() if v >= limite}
    VISTOS.parent.mkdir(exist_ok=True)
    VISTOS.write_text(json.dumps(vistos, ensure_ascii=False, indent=0, sort_keys=True))
    if primeira:
        print("Primeira execução: lista de vistos criada.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
