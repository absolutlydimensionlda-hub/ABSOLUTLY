"""Interface de linha de comandos: `absolutly --help`."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import typer
import yaml
from rich.console import Console
from rich.table import Table

from .config import Settings
from .pipeline import STEPS, Pipeline, PipelineOptions
from .storage import Workspace

app = typer.Typer(
    help="Alibaba -> imagens profissionais -> landing page -> OLX PT + VSN", no_args_is_help=True
)
olx_app = typer.Typer(help="Utilitários da OLX Partner API")
app.add_typer(olx_app, name="olx")
console = Console()


def _progress(step: str, msg: str) -> None:
    colors = {"error": "red", "done": "green"}
    console.print(f"[{colors.get(step, 'cyan')}]{step:>8}[/] {msg}")


def _opts(
    steps: str | None,
    from_step: str | None,
    dry_run: bool,
    no_ai: bool,
    force: bool,
    price: float | None,
    category: int | None,
    tags: str | None,
) -> PipelineOptions:
    selected = set(STEPS)
    if steps:
        selected = {s.strip() for s in steps.split(",") if s.strip()}
        bad = selected - set(STEPS)
        if bad:
            raise typer.BadParameter(f"Passos desconhecidos: {', '.join(bad)}. Válidos: {', '.join(STEPS)}")
    if from_step:
        if from_step not in STEPS:
            raise typer.BadParameter(f"--from tem de ser um de: {', '.join(STEPS)}")
        selected = {s for s in STEPS[STEPS.index(from_step) :] if s in selected}
    overrides: dict = {}
    if price is not None:
        overrides["price_eur"] = price
    if category is not None:
        overrides["olx_category_id"] = category
    if tags:
        overrides["tags"] = [t.strip() for t in tags.split(",") if t.strip()]
    return PipelineOptions(
        steps=selected, dry_run=dry_run, use_ai=not no_ai, force=force, overrides=overrides
    )


@app.callback()
def _main(verbose: bool = typer.Option(False, "--verbose", "-v")):
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.WARNING, format="%(levelname)s %(name)s: %(message)s"
    )


@app.command()
def run(
    urls: list[str] = typer.Argument(None, help="URLs de produtos Alibaba"),
    config: Path | None = typer.Option(
        None, "--config", "-c", help="YAML com lista de produtos (ver config/pipeline.example.yaml)"
    ),
    urls_file: Path | None = typer.Option(None, "--urls-file", help="Ficheiro de texto com um URL por linha"),
    steps: str | None = typer.Option(
        None, help=f"Passos a executar, separados por vírgula: {','.join(STEPS)}"
    ),
    from_step: str | None = typer.Option(
        None, "--from", help="Retomar a partir deste passo (reutiliza o estado guardado)"
    ),
    dry_run: bool = typer.Option(False, help="Não envia nada para OLX/VSN; guarda apenas os payloads"),
    no_ai: bool = typer.Option(False, help="Sem Claude: copy determinística e sem triagem de fotos"),
    force: bool = typer.Option(False, help="Reprocessa as imagens mesmo que já existam"),
    price: float | None = typer.Option(None, help="Preço de venda em EUR (sobrepõe o cálculo automático)"),
    category: int | None = typer.Option(None, help="ID de categoria OLX"),
    tags: str | None = typer.Option(None, help="Tags separadas por vírgula"),
):
    """Executa o fluxo completo para um ou mais produtos."""
    all_urls: list[str] = list(urls or [])
    per_url_overrides: dict[str, dict] = {}
    step_filter: set[str] | None = None
    if urls_file:
        all_urls += [
            line.strip()
            for line in urls_file.read_text().splitlines()
            if line.strip() and not line.startswith("#")
        ]
    if config:
        cfg = yaml.safe_load(config.read_text()) or {}
        for item in cfg.get("products", []):
            if isinstance(item, str):
                all_urls.append(item)
            elif isinstance(item, dict) and item.get("url"):
                all_urls.append(item["url"])
                per_url_overrides[item["url"]] = {k: v for k, v in item.items() if k != "url"}
        if isinstance(cfg.get("steps"), dict):
            step_filter = {k for k, v in cfg["steps"].items() if v}
    if not all_urls:
        raise typer.BadParameter("Indica pelo menos um URL, --urls-file ou --config.")

    opts = _opts(steps, from_step, dry_run, no_ai, force, price, category, tags)
    if step_filter is not None:
        opts.steps &= step_filter
    pipeline = Pipeline(Settings())
    results = pipeline.run_many(all_urls, opts, _progress, per_url_overrides)
    _print_products(results)
    if len(results) < len(all_urls):
        raise typer.Exit(code=1)


@app.command("list")
def list_cmd():
    """Lista os produtos já processados e o estado das publicações."""
    _print_products(Workspace(Settings().data_dir).list_products())


@app.command()
def show(slug: str):
    """Mostra o registo completo de um produto (JSON)."""
    p = Workspace(Settings().data_dir).load(slug)
    if not p:
        raise typer.BadParameter(f"Produto '{slug}' não encontrado.")
    console.print_json(p.model_dump_json())


@app.command()
def rebuild_site():
    """Regenera todas as landing pages, índice, sitemap e robots em docs/ a partir do estado guardado."""
    s = Settings()
    pipeline = Pipeline(s)
    products = pipeline.ws.list_products()
    for p in products:
        if p.listing:
            pipeline.landing.render(p)
            pipeline.ws.save(p)
    pipeline.landing.render_index(products)
    console.print(f"[green]Site regenerado em {s.site_dir}/ ({len(products)} produtos)")


@olx_app.command("auth-url")
def olx_auth_url(
    redirect_uri: str = typer.Argument(..., help="URL de redirecionamento registado na app OLX"),
):
    """Imprime o URL para autorizar a app na tua conta OLX (fluxo authorization_code)."""
    console.print(Pipeline(Settings()).olx.client.authorize_url(redirect_uri))


@olx_app.command("auth-code")
def olx_auth_code(code: str, redirect_uri: str):
    """Troca o `code` devolvido pela OLX por tokens (guarda refresh_token em .olx_token.json)."""
    tok = Pipeline(Settings()).olx.client.exchange_code(code, redirect_uri)
    console.print(
        f"[green]OK.[/] refresh_token: {tok.get('refresh_token')}\nGuarda-o em OLX_REFRESH_TOKEN no .env."
    )


@olx_app.command("categories")
def olx_categories(query: str = typer.Argument(None, help="Texto para sugestão de categoria")):
    """Lista categorias OLX (ou sugestões para um texto)."""
    client = Pipeline(Settings()).olx.client
    data = client.suggest_category(query) if query else client.categories()
    console.print_json(json.dumps(data, ensure_ascii=False))


@olx_app.command("attributes")
def olx_attributes(category_id: int):
    """Mostra os atributos (e quais são obrigatórios) de uma categoria OLX."""
    data = Pipeline(Settings()).olx.client.category_attributes(category_id)
    console.print_json(json.dumps(data, ensure_ascii=False))


@olx_app.command("cities")
def olx_cities(query: str = typer.Argument(..., help="Nome (parcial) da cidade")):
    """Procura o city_id de uma cidade para OLX_CITY_ID."""
    client = Pipeline(Settings()).olx.client
    cities = client.cities(q=query) or []
    cities = [c for c in cities if query.lower() in str(c.get("name", "")).lower()] or cities
    console.print_json(json.dumps(cities[:30], ensure_ascii=False))


def _print_products(products) -> None:
    if not products:
        console.print("[yellow]Sem produtos.[/]")
        return
    t = Table(title="Produtos")
    for col in ("slug", "título", "preço €", "imgs", "tempo", "landing", "OLX", "VSN"):
        t.add_column(col)
    for p in products:
        olx = p.publications.get("olx")
        vsn = p.publications.get("vsn")
        total = sum(x.seconds for x in p.timings)
        t.add_row(
            p.slug,
            p.display_title[:44],
            f"{p.pricing.sale_price_eur or '-'}",
            str(len(p.best_images)),
            f"{total:.0f}s" if total else "-",
            p.landing_url or "-",
            olx.status.value if olx else "-",
            vsn.status.value if vsn else "-",
        )
    console.print(t)


if __name__ == "__main__":  # pragma: no cover
    app()
