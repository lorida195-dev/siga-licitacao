# Radar de licitações

Robô que roda todo dia às 7h (Brasília) no GitHub Actions, procura editais novos e manda um resumo por e-mail. A execução leva uns 25 minutos, porque o arquivo do TCE-RS é grande (cerca de 290 MB).

**Fontes**
- PNCP: API oficial de consulta (`/contratacoes/publicacao`), editais publicados nos últimos dias, nas modalidades escolhidas.
- TCE-RS: dados abertos do LicitaCon (arquivo do ano, atualizado diariamente), licitações com edital publicado e abertura futura.

**Critérios de filtro** (em `config/perfil.json`)
- grupos de palavras-chave, cada um marcado como compatibilidade `direta` ou `analisar`
- palavras para excluir
- UFs (vazio = Brasil todo) e UFs prioritárias (aparecem primeiro)
- modalidades do PNCP (4 concorrência eletrônica, 5 concorrência presencial, 6 pregão eletrônico, 7 pregão presencial, 8 dispensa, 12 credenciamento)
- valor mínimo e máximo, e se inclui editais sem valor
- tipo de objeto: `todos`, `material` ou `servico`

O e-mail traz o resumo (compatíveis diretos, para analisar, material/serviço, faixas de valor até R$ 50 mil, até R$ 250 mil e acima) e a lista com link de cada edital, mais um CSV anexo. Cada edital só é avisado uma vez (`estado/vistos.json`).

## Configurar o e-mail

Em **Settings → Secrets and variables → Actions → New repository secret**, crie:

| Nome | Valor |
|---|---|
| `EMAIL_DESTINO` | e-mail que recebe os alertas (vários separados por vírgula) |
| `GMAIL_USUARIO` | conta Gmail que envia |
| `GMAIL_SENHA_APP` | senha de app do Gmail: myaccount.google.com/apppasswords (precisa da verificação em duas etapas ativa) |

Sem esses segredos o robô funciona do mesmo jeito, mas publica o resumo como uma *issue* no repositório, e o GitHub avisa por e-mail.

## Rodar na hora

Aba **Actions → Radar diário de licitações → Run workflow**.

## Testar localmente

```
python3 radar.py --sem-envio --sem-pncp --tce-csv tests/exemplo_tce.csv
```
