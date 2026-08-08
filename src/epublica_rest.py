"""Núcleo REST do e-Publica — o que é comum a qualquer fluxo migrado de Playwright
para HTTP (liquidação, INEX, …).

Reúne três coisas que já haviam sido descobertas na migração da Liquidação e agora
servem a todos os fluxos:

1. **Trace como template** (`load_trace` / `template`). Os endpoints do e-Publica
   recebem entity-graphs enormes (centenas de campos). Em vez de montá-los à mão,
   capturamos um fluxo real com `src.api.attach_capture(..., with_response=True)` e
   usamos os `request_body` como TEMPLATES, substituindo só o que varia.

2. **`REPLACE_PROPERTY`** (`apply_replace_properties`). Os `serverActions` não
   devolvem um pojo pronto: devolvem a LISTA de ações que o front-end aplicaria.
   Replicar isso é o que faz o auto-fill funcionar para registros diferentes do
   que foi capturado.

3. **Soft-validation ("Atenção")** — ver `Rest.call`. Quando uma regra de negócio
   pede confirmação, o servidor responde **409** com uma lista de objetos CONFIRM.
   O SPA reenvia a MESMA requisição (corpo idêntico, byte a byte) acrescentando o
   header **`x-epublica-confirms`** = JSON da lista, URL-encoded, com
   `"confirmed": true` em cada item. É assim que somem os modais "[RW-0004]
   documentos com validade vencida", "[RW-7032] sem bloqueio orçamentário" etc.
"""

from __future__ import annotations

import json
import time
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from urllib.parse import quote

import httpx

REST_BASE = "https://itajai.e-publica.net/epublica"


# ---------------------------------------------------------------------------
# Trace como template
# ---------------------------------------------------------------------------

_CACHE_TRACE: dict = {}


def load_trace(path: str | Path) -> list[dict]:
    """Carrega um trace JSONL gravado por `src.api.attach_capture`, com cache por arquivo.

    O cache fica aqui e não em cada `*_api.py` porque os traces têm MBs e são relidos a
    cada item do lote — cada módulo mantinha o seu, duplicando código e memória. A chave
    inclui o mtime, então reenxugar o arquivo no meio de uma sessão não devolve dado velho.
    """
    p = Path(path)
    chave = (str(p.resolve()), p.stat().st_mtime_ns)
    if chave not in _CACHE_TRACE:
        with p.open(encoding="utf-8") as fh:
            _CACHE_TRACE[chave] = [json.loads(line) for line in fh]
    return _CACHE_TRACE[chave]


def template(records: list[dict], method: str, url_contains: str, occurrence: int = 0):
    """request_body (parseado) da n-ésima requisição method+url_contains do trace."""
    seen = 0
    for rec in records:
        if rec["method"] != method or url_contains not in rec["url"]:
            continue
        if rec.get("request_body") is None:
            continue
        if seen == occurrence:
            return json.loads(rec["request_body"])
        seen += 1
    raise LookupError(f"template not found: {method} {url_contains} #{occurrence}")


# ---------------------------------------------------------------------------
# Formatação
# ---------------------------------------------------------------------------

def br_money(value) -> str:
    """3200 -> '3.200,00' (formato brasileiro, 2 casas)."""
    d = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{d:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def to_iso(data) -> str:
    """'06/07/2026' -> '2026-07-06'. Aceita já-ISO, date e datetime."""
    if isinstance(data, (date, datetime)):
        return data.strftime("%Y-%m-%d")
    data = str(data).strip()
    if "-" in data and len(data.split("-")[0]) == 4:
        return data
    return datetime.strptime(data, "%d/%m/%Y").strftime("%Y-%m-%d")


def to_br(data) -> str:
    return datetime.strptime(to_iso(data), "%Y-%m-%d").strftime("%d/%m/%Y")


# ---------------------------------------------------------------------------
# REPLACE_PROPERTY (o que o SPA faz com o retorno de serverActions)
# ---------------------------------------------------------------------------

def apply_replace_properties(pojo: dict, actions) -> None:
    """Aplica no `pojo` as ações REPLACE_PROPERTY devolvidas por um serverActions.

    Cada ação traz `params.dstProperty` (caminho possivelmente pontuado) e
    `params.valueProperty` (uma STRING JSON: 'null', '"Não"', 'true', '{...}')."""
    for act in actions or []:
        if act.get("actionType") != "REPLACE_PROPERTY":
            continue
        params = act.get("params") or {}
        dst = params.get("dstProperty")
        raw = params.get("valueProperty")
        if not dst:
            continue
        try:
            value = json.loads(raw) if isinstance(raw, str) else raw
        except (json.JSONDecodeError, TypeError):
            value = raw
        parts = dst.split(".")
        node = pojo
        for key in parts[:-1]:
            nxt = node.get(key)
            if not isinstance(nxt, dict):
                nxt = {}
                node[key] = nxt
            node = nxt
        node[parts[-1]] = value


# ---------------------------------------------------------------------------
# Cliente REST
# ---------------------------------------------------------------------------

def confirms_header(confirms) -> str:
    """Monta o valor do header `x-epublica-confirms` a partir da lista de CONFIRM
    devolvida num 409: marca cada item como confirmado e URL-encoda o JSON."""
    marked = [{**c, "confirmed": True} for c in confirms]
    return quote(json.dumps(marked, ensure_ascii=False, separators=(",", ":")))


def pending_confirms(payload) -> list | None:
    """Se `payload` (corpo de um 409) for a lista de soft-validations que o servidor
    quer ver confirmadas, devolve-a; senão None (= erro de verdade)."""
    if isinstance(payload, list) and payload and all(isinstance(x, dict) for x in payload):
        if all(x.get("type") in ("CONFIRM", "WARNING") for x in payload):
            return payload
    return None


class Rest:
    """Wrapper fino sobre httpx.Client: monta `/rest/{alias}/secure/...`, injeta o
    `exercicio`, registra o status de cada passo e trata as confirmações.

    `auto_confirm=True` (padrão) reenvia automaticamente a requisição com o header
    `x-epublica-confirms` quando o servidor responde 409 pedindo confirmação — é o
    equivalente HTTP do `_confirm_atencao_all` do caminho Playwright.
    """

    def __init__(self, client: httpx.Client, *, alias: str, exercicio, log: list | None = None,
                 auto_confirm: bool = True):
        self.client = client
        self.alias = alias
        self.exercicio = exercicio
        self.log = log if log is not None else []
        self.auto_confirm = auto_confirm

    def _url(self, resource: str) -> str:
        return f"/rest/{self.alias}/secure/{resource.lstrip('/')}"

    @staticmethod
    def _parse(r: httpx.Response):
        try:
            return r.json()
        except (json.JSONDecodeError, ValueError):
            return r.text

    def _request(self, method, url, **kwargs) -> httpx.Response:
        """Requisição com retry para falhas de REDE (DNS, conexão, timeout).

        Rodando dezenas de INEX em paralelo, um soluço de resolução de nome derrubava o
        item inteiro — e não é erro de negócio, é ruído de rede. Erros HTTP (4xx/5xx) NÃO
        são repetidos aqui: quem decide o que fazer com eles é o `call`.

        ⚠️ O QUE é repetido depende do momento da falha:
          - falha ao ABRIR a conexão (`ConnectError`/`ConnectTimeout`): a requisição não
            chegou ao servidor, então repetir é sempre seguro;
          - falha DEPOIS de enviar (`ReadTimeout`/`RemoteProtocolError`): o servidor pode
            ter processado. Repetir um POST aqui duplicaria o registro — o e-Publica é
            lento (o Liberar leva ~35s) e um pico de latência viraria contrato duplicado.
            Por isso só GET/PUT (idempotentes) são repetidos nesse caso.
        """
        antes_de_enviar = (httpx.ConnectError, httpx.ConnectTimeout)
        depois_de_enviar = (httpx.ReadTimeout, httpx.RemoteProtocolError)
        repetiveis = antes_de_enviar + (
            depois_de_enviar if method.upper() in ("GET", "PUT", "HEAD") else ()
        )
        ultimo = None
        for tentativa in range(3):
            try:
                return self.client.request(method, url, **kwargs)
            except repetiveis as e:
                ultimo = e
                if tentativa < 2:
                    time.sleep(1.5 * (tentativa + 1))
        raise ultimo  # type: ignore[misc]

    def call(self, name: str, method: str, resource: str, *, json_body=None, params=None,
             headers=None, **kwargs):
        url = self._url(resource)
        qs = {"exercicio": self.exercicio, **(params or {})}
        r = self._request(method, url, params=qs, json=json_body, headers=headers, **kwargs)
        entry = {"step": name, "status": r.status_code, "ok": r.is_success}
        self.log.append(entry)

        if r.status_code == 409 and self.auto_confirm:
            confirms = pending_confirms(self._parse(r))
            if confirms:
                entry["confirmed"] = [c.get("code") or c.get("message", "")[:60] for c in confirms]
                hdrs = {**(headers or {}), "x-epublica-confirms": confirms_header(confirms)}
                r = self._request(method, url, params=qs, json=json_body, headers=hdrs, **kwargs)
                entry2 = {"step": f"{name}+confirm", "status": r.status_code, "ok": r.is_success}
                self.log.append(entry2)
                entry = entry2

        if not r.is_success:
            entry["error"] = r.text[:1000]
            raise RuntimeError(f"[{name}] HTTP {r.status_code}: {r.text[:500]}")
        return self._parse(r)

    # açúcar
    def get(self, name, resource, **kw):
        return self.call(name, "GET", resource, **kw)

    def post(self, name, resource, json_body=None, **kw):
        return self.call(name, "POST", resource, json_body=json_body, **kw)

    def put(self, name, resource, json_body=None, **kw):
        return self.call(name, "PUT", resource, json_body=json_body, **kw)
