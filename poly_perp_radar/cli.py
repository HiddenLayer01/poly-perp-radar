"""CLI entrypoint for Poly-Perp Radar (Free Live Scanner + Watch-Only USDC Paywalled API)."""

from __future__ import annotations

import json
from typing import Annotated

import typer
import uvicorn

from poly_perp_radar.config import load_lab_config
from poly_perp_radar.scanner import run_full_scan
from poly_perp_radar.server import create_shovel_app

app = typer.Typer(name="poly-perp-radar", no_args_is_help=True)


@app.command()
def scan(
    hurdle: Annotated[float, typer.Option("--hurdle", help="Benchmark DeFi USDC hurdle APR (%)")] = 7.0,
) -> None:
    """Run one live read-only Polymarket + OKX + Hyperliquid + DeFiLlama scan."""
    report = run_full_scan(hurdle_apr_pct=hurdle)
    typer.echo(json.dumps(report, indent=2, ensure_ascii=False))


@app.command()
def serve(
    host: Annotated[str, typer.Option("--host")] = "0.0.0.0",
    port: Annotated[int, typer.Option("--port")] = 8787,
    no_poll: Annotated[bool, typer.Option("--no-poll")] = False,
) -> None:
    """Start the FastAPI Alert & Watch-Only USDC Subscription Server."""
    cfg = load_lab_config()
    uvicorn.run(create_shovel_app(config=cfg, enable_background_poll=not no_poll), host=host, port=port)


if __name__ == "__main__":
    app()
