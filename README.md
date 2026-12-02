# Absolutly — Alibaba → imagens profissionais → landing page → OLX Portugal + VSN

Fluxo automático de captação e publicação de produtos:

```
URL Alibaba ──► scrape ──► analyze ──► enhance ──► landing ──► publish_olx ──► publish_vsn
                (dados +    (Claude:     (imagens    (docs/<slug>/  (Partner API v2)  (REST JSON)
                 fotos)      copy PT-PT   estúdio)    GitHub Pages)
                             + triagem
                             de fotos)
```

| Passo | O que faz | Tecnologia |
|---|---|---|
| `scrape` | Abre a página do produto no Alibaba (um único Chromium reutilizado no lote, imagens/fontes/trackers bloqueados), extrai título, descrição, preço/MOQ, atributos, fornecedor e fotos originais; descarrega as fotos em paralelo e remove duplicados por hash percetual. | Playwright + parser puro |
| `analyze` | **Uma** chamada ao Claude com os dados e as fotos originais (reduzidas): gera o copy de venda em PT-PT (título, benefícios, descrição HTML, specs, SEO, título/descrição OLX, categoria) **e** faz a triagem das fotos (pontuação, alt, marcas de água, fotos que não são o produto). Calcula o preço de venda em EUR. | Claude (`messages.parse`) |
| `enhance` | Só nas fotos aprovadas: recorte (rembg opcional), contraste/nitidez, tela de estúdio branca com sombra, versão "hero" com gradiente da marca, JPEG + WebP em dois tamanhos. Em paralelo e com cache (não repete trabalho já feito). | Pillow, rembg |
| `landing` | Landing page estática e responsiva (galeria com `srcset`, preço, CTA WhatsApp/OLX, JSON-LD `Product`), índice do catálogo, `sitemap.xml` e `robots.txt` em `docs/`. | Jinja2, GitHub Pages |
| `publish_olx` | Valida o anúncio (imagens públicas, categoria, atributos obrigatórios da categoria, tamanhos), cria ou atualiza na OLX Portugal e ativa-o. Retries automáticos em 429/5xx. | httpx, OAuth2 |
| `publish_vsn` | Envia o produto normalizado (JSON) para o endpoint do site de venda VSN, com retries. | httpx |

Cada produto fica em `data/products/<slug>/` (`product.json`, `analysis.json`, `olx_payload.json`, `vsn_payload.json`)
e cada execução grava um relatório com tempos por passo em `data/runs/`. Qualquer passo pode ser repetido ou
retomado com `--from`.

## Instalação

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[rembg,dev]"        # rembg é opcional (remoção de fundo por IA local)
python -m playwright install chromium
cp .env.example .env                 # preencher credenciais e contactos
```

## Utilização

```bash
# Fluxo completo para um produto (publica na OLX e VSN se as credenciais existirem)
absolutly run "https://www.alibaba.com/product-detail/..._1601234567890.html"

# Vários produtos, sem publicar (guarda apenas os payloads)
absolutly run --urls-file urls.txt --dry-run

# Lote a partir de YAML (preço/categoria/atributos por produto) — ver config/pipeline.example.yaml
absolutly run --config config/pipeline.yaml

# Retomar a partir de um passo (reutiliza dados, análise e imagens já processadas)
absolutly run <url> --from enhance
absolutly run <url> --steps publish_olx --category 1234
absolutly run <url> --from enhance --force      # reprocessar imagens

# Sem Claude (copy determinística; útil para testes)
absolutly run <url> --no-ai --dry-run

absolutly list                # estado de todos os produtos (com tempos)
absolutly show <slug>         # JSON completo
absolutly rebuild-site        # regenera docs/ (páginas, índice, sitemap) a partir do estado guardado
```

### Ordem recomendada em produção

1. `absolutly run <url> --steps scrape,analyze,enhance,landing`
2. `git add docs data/products && git commit && git push` → o GitHub Pages publica `docs/`
3. `absolutly run <url> --from publish_olx` → a OLX vai buscar as imagens aos URLs públicos.

O workflow **Publicar produto** (`.github/workflows/publish.yml`, `workflow_dispatch`) faz exatamente isto:
gera a landing page, faz commit, espera pelo Pages e depois publica na OLX/VSN.

## Configuração (`.env`)

| Variável | Descrição |
|---|---|
| `ANTHROPIC_API_KEY` | Chave da API Claude. Sem ela, o fluxo usa copy de fallback e mantém todas as fotos. |
| `ABSOLUTLY_CLAUDE_MODEL`, `ABSOLUTLY_CLAUDE_EFFORT` | Modelo e nível de esforço (`low`…`max`); `medium` corta custo com pouca perda em produtos simples. |
| `ABSOLUTLY_AI_IMAGE_MAX_PX` | Lado maior das fotos enviadas ao Claude (768 por omissão; menos pixels = menos tokens). |
| `ABSOLUTLY_SITE_BASE_URL` | URL público do GitHub Pages. Os URLs das imagens enviadas à OLX derivam daqui. |
| `ABSOLUTLY_CONTACT_*`, `ABSOLUTLY_WHATSAPP` | Contactos usados na landing page e no anúncio OLX. |
| `ABSOLUTLY_COST_BASIS` | Que preço do intervalo Alibaba usar como custo: `max` (escalão mais pequeno, por omissão), `min`, `avg`. |
| `ABSOLUTLY_USD_EUR_RATE`, `ABSOLUTLY_SHIPPING_EUR`, `ABSOLUTLY_MARGIN_MULTIPLIER`, `ABSOLUTLY_FEES_RATE`, `ABSOLUTLY_VAT_RATE` | Preço = ((custo × taxa) + envio) × margem × (1 + taxas) × (1 + IVA), arredondado a ,99. |
| `ABSOLUTLY_USE_REMBG`, `ABSOLUTLY_IMAGE_SIZE`, `ABSOLUTLY_WATERMARK_TEXT`, `ABSOLUTLY_MAX_IMAGES`, `ABSOLUTLY_WORKERS` | Opções de imagem e paralelismo. |
| `ABSOLUTLY_HEADLESS`, `ABSOLUTLY_CHROMIUM_PATH`, `ABSOLUTLY_SCRAPE_RETRIES` | Browser do scraper. |
| `OLX_CLIENT_ID`, `OLX_CLIENT_SECRET`, `OLX_REFRESH_TOKEN` | App registada em <https://developer.olx.pt>. Para publicar em nome da conta é preciso o token de utilizador (ver abaixo). |
| `OLX_CITY_ID`, `OLX_DISTRICT_ID`, `OLX_DEFAULT_CATEGORY_ID`, `OLX_ADVERTISER_TYPE`, `OLX_AUTO_ACTIVATE` | Localização e categoria por omissão (a categoria pode ser sugerida pela API a partir do título). |
| `VSN_API_URL`, `VSN_API_TOKEN`, `VSN_AUTH_HEADER`, `VSN_AUTH_SCHEME` | Endpoint REST da VSN. |

### Ligar a conta OLX (uma vez)

```bash
absolutly olx auth-url https://a-tua-app/callback   # abre o URL, autoriza, copia o ?code=
absolutly olx auth-code <code> https://a-tua-app/callback
absolutly olx cities Lisboa                          # descobrir OLX_CITY_ID
absolutly olx categories "garrafa térmica"          # sugestão de categoria
absolutly olx attributes 1234                        # atributos (obrigatórios) de uma categoria
```

Se uma categoria exigir atributos além de `state`, define-os por produto no YAML (`olx_attributes: {brand: "..."}`).

## VSN

Não encontrei documentação pública de uma API da VSN, por isso `publishers/vsn.py` é um publicador REST
genérico: faz `POST` de um JSON normalizado (`sku`, `title`, `description_html`, `price`, `images`, `specs`,
`landing_url`, …) para `VSN_API_URL` com o header de autenticação configurado. Se a VSN usar WooCommerce,
Shopify ou um formulário próprio, basta adaptar `build_payload`/`_send` nessa classe; o resto do fluxo não muda.

## Limitações conhecidas

- O Alibaba usa proteção anti-bot agressiva. O scraper bloqueia recursos desnecessários, usa um User-Agent de
  browser real, extrai dados de várias fontes (JSON-LD, `window.detailData`, Open Graph, HTML) e repete em caso
  de falha, mas pode ser necessário `ABSOLUTLY_HEADLESS=false` ou um IP residencial. Em caso de CAPTCHA, o erro é explícito.
- A OLX só aceita imagens por URL público, daí a landing page ter de estar publicada antes do anúncio.
- A remoção de fundo por IA (`rembg`) descarrega um modelo (~170 MB) na primeira execução; sem ela é usado um
  recorte automático de fundo uniforme.

## Desenvolvimento

```bash
pytest -q          # testes (parser, imagens, dedup, preço, landing, publicadores com HTTP simulado, fluxo completo)
ruff check src tests
```
