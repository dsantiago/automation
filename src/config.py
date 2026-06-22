"""Configuração do fluxo INEX, carregada de INEX/info.toml.

`Cfg` é um dataclass picklable (necessário para os workers de multiprocessing
'spawn'). Os passos leem os valores daqui; para os helpers legados (que ainda
leem globais de módulo) use `ui.apply_config(cfg)`, que empurra os valores para
create_inex / create_processo.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Cfg:
    raw: dict = field(default_factory=dict)
    emissao: str | None = None
    centro_custo: str = "0234"
    material: str = "101959"
    despesa: str = ""              # vem do info.toml (sem fallback mockado)
    responsavel_juridico: str = "96"
    tipo_entrega: str = "Fracionada"
    forma_pagamento: str = "A prazo"
    url_publicacao: str = "https://intranet2.itajai.sc.gov.br/jornal-municipio/portal/"
    contrato_sufixo: str = ""          # vem do info.toml (ex.: "-FCI")
    responsaveis: list = field(default_factory=list)  # vem do info.toml
    test: int | None = None

    @property
    def test_prefix(self) -> str:
        """info.toml `test = N` → "TEST0N-"; vazio em produção. Mesma fórmula que
        create_inex._apply_config, para a Descrição/Número casarem nas buscas."""
        return f"TEST{int(self.test):02d}-" if self.test else ""


def load_cfg(path: str | Path = "INEX/info.toml") -> Cfg:
    p = Path(path)
    raw: dict = {}
    if p.exists():
        with open(p, "rb") as f:
            raw = tomllib.load(f)
    c = Cfg(raw=raw)
    c.emissao = raw.get("emissao")
    c.centro_custo = raw.get("centro_custo", c.centro_custo)
    c.material = raw.get("material", c.material)
    c.despesa = raw.get("despesa", c.despesa)
    c.responsavel_juridico = raw.get("responsavel_juridico", c.responsavel_juridico)
    c.tipo_entrega = raw.get("tipo_entrega", c.tipo_entrega)
    c.forma_pagamento = raw.get("forma_pagamento", c.forma_pagamento)
    c.url_publicacao = raw.get("url_publicacao", c.url_publicacao)
    c.contrato_sufixo = raw.get("contrato_sufixo", c.contrato_sufixo)
    c.responsaveis = raw.get("responsaveis", c.responsaveis)
    c.test = raw.get("test")
    return c
