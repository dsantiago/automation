"""
Protótipo: cria uma "Liquidação de Empenho" no e-Publica via HTTP direto (httpx),
substituindo a navegação Playwright por chamadas de API ao backend SPA.

O "criar liquidação" é um WIZARD COM ESTADO no servidor. A máquina de estados foi
mapeada a partir de um create bem-sucedido capturado em `EMPENHOS/create_trace.jsonl`
(empenho 361/2026, internalId=1280). Este módulo usa os `request_body` daquele trace
como TEMPLATES e apenas substitui os campos que variam por liquidação.

Sequência (ids threaded entre passos):
  1  GET  empenhoLiquidacao/wizard/wizard            -> internalId (nasce aqui)
  2  POST empenho-consulta/listAll (search numero)   -> grafo do empenho (id, valor, pessoa)
  3  POST stepUm/serverActions (EMPENHO_KEY)          -> REPLACE_PROPERTY (auto-fill)
  4  POST stepUm/wizard/step/validate                -> grava passo 1 no rascunho
  5  POST wizard/disable-steps
  6  POST stepTres/form                               -> idPessoaEmpenho, valorEmpenho
  7  POST stepTres/documento/draft                    -> draftTaskId
  8  POST documentofiscal/diversos/form               -> template do Diversos (pessoa/emitente)
  9  POST documentofiscal/diversos/save               -> Diversos salvo (novo id)
 10  POST stepTres/documento/merge                    -> anexa o Diversos ao rascunho
 11  POST stepTres/wizard/step/add                    -> finaliza passo 3
 12  POST wizard/save {internalId, step:2}            -> COMMIT (só isto persiste)

SEGURANÇA: `commit=False` (padrão) roda os passos 1..11 (monta o rascunho descartável)
e NÃO chama o passo 12 (wizard/save). Nada persiste de verdade sem o commit.
"""

from __future__ import annotations

import copy
import json
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import httpx

TRACE_PATH = Path(__file__).resolve().parent.parent / "EMPENHOS" / "create_trace.jsonl"


# ---------------------------------------------------------------------------
# Template loading (o trace é a fonte de verdade dos pojos)
# ---------------------------------------------------------------------------

def _load_trace() -> list[dict]:
    with TRACE_PATH.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def _template(records: list[dict], method: str, url_contains: str, occurrence: int = 0):
    """Retorna o request_body (parseado) da n-ésima requisição method+url_contains."""
    seen = 0
    for rec in records:
        if rec["method"] != method or url_contains not in rec["url"]:
            continue
        if seen == occurrence:
            return json.loads(rec["request_body"])
        seen += 1
    raise LookupError(f"template not found: {method} {url_contains} #{occurrence}")


# ---------------------------------------------------------------------------
# Formatação / valores
# ---------------------------------------------------------------------------

def _br_money(value) -> str:
    """3200 -> '3.200,00' (formato brasileiro, 2 casas)."""
    d = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    s = f"{d:,.2f}"  # '3,200.00'
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def _to_iso(data: str) -> str:
    """'06/07/2026' -> '2026-07-06'. Aceita já-ISO."""
    if isinstance(data, (date, datetime)):
        return data.strftime("%Y-%m-%d")
    data = data.strip()
    if "-" in data and len(data.split("-")[0]) == 4:
        return data
    return datetime.strptime(data, "%d/%m/%Y").strftime("%Y-%m-%d")


def _to_br(data: str) -> str:
    return datetime.strptime(_to_iso(data), "%Y-%m-%d").strftime("%d/%m/%Y")


# ---------------------------------------------------------------------------
# Aplicador de REPLACE_PROPERTY (o que o front-end faz com o retorno de serverActions)
# ---------------------------------------------------------------------------

def _apply_replace_properties(pojo: dict, actions: list[dict]) -> None:
    """serverActions devolve uma lista de ações REPLACE_PROPERTY: cada uma tem
    params.dstProperty (caminho, possivelmente pontuado) e params.valueProperty
    (uma STRING JSON, ex: 'null', '"Não"', 'true', '{...}'). Replica o que o SPA
    faz: seta pojo[dstProperty] = json.loads(valueProperty)."""
    for act in actions:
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

class _Rest:
    """Wrapper fino sobre httpx.Client que monta URLs /rest/{alias}/secure/... e
    registra o status de cada passo."""

    def __init__(self, client: httpx.Client, *, alias: str, exercicio, log: list):
        self.client = client
        self.alias = alias
        self.exercicio = exercicio
        self.log = log

    def _url(self, resource: str) -> str:
        return f"/rest/{self.alias}/secure/{resource}"

    def call(self, name: str, method: str, resource: str, *, json_body=None):
        url = self._url(resource)
        params = {"exercicio": self.exercicio}
        r = self.client.request(method, url, params=params, json=json_body)
        entry = {"step": name, "status": r.status_code, "ok": r.is_success}
        self.log.append(entry)
        if not r.is_success:
            entry["error"] = r.text[:1000]
            raise RuntimeError(
                f"[{name}] HTTP {r.status_code}: {r.text[:500]}"
            )
        # respostas podem ser JSON (dict/list) ou vazias
        try:
            return r.json()
        except json.JSONDecodeError:
            return r.text


# ---------------------------------------------------------------------------
# Função principal
# ---------------------------------------------------------------------------

def criar_liquidacao(
    client: httpx.Client,
    *,
    exercicio,
    empenho_numero: str,
    data: str,
    valor,
    diversos_numero: str,
    alias: str = "itajai",
    commit: bool = False,
    steps_log: list | None = None,
) -> dict:
    """Executa a sequência do wizard de Liquidação de Empenho via HTTP.

    Args:
        client:          httpx.Client autenticado (Bearer) — ver src.api.make_client.
        exercicio:       id do exercício (184 = 2026).
        empenho_numero:  ex. "360/2026" (ou só "360") — número do empenho alvo.
        data:            data do movimento/emissão, "dd/mm/aaaa" ou ISO.
        valor:           valor da PARCELA (numérico), ex. 3200.
        diversos_numero: texto do campo "Número" do Diversos, ex. "360/2026 - P02".
        commit:          se True, chama wizard/save (PERSISTE). Se False (padrão),
                         monta o rascunho e para antes do commit — nada persiste.
        steps_log:       lista opcional onde o status de cada passo é anexado (útil
                         para inspecionar o progresso mesmo se um passo falhar).

    Retorna dict com: internalId, draftTaskId, idPessoaEmpenho, empenho_id,
    diversos_id, steps (lista status por passo), committed (bool) e, se commit,
    save_result.
    """
    records = _load_trace()
    log = steps_log if steps_log is not None else []
    rest = _Rest(client, alias=alias, exercicio=exercicio, log=log)

    bare_numero = str(empenho_numero).split("/", 1)[0].strip()
    numero_int = int(bare_numero)
    data_iso = _to_iso(data)
    data_br = _to_br(data)
    valor_num = float(Decimal(str(valor)))
    valor_fmt = _br_money(valor_num)

    result: dict = {
        "internalId": None,
        "empenho_id": None,
        "idPessoaEmpenho": None,
        "draftTaskId": None,
        "diversos_id": None,
        "committed": False,
        "steps": rest.log,
    }

    # -- 1. wizard/wizard -> internalId ------------------------------------
    wiz = rest.call("1.wizard", "GET", "empenhoLiquidacao/wizard/wizard")
    internal_id = wiz["id"]
    result["internalId"] = internal_id

    # -- 2. empenho-consulta/listAll (search numero) -> grafo do empenho ----
    search_tpl = _template(records, "POST", "empenho-consulta/listAll", occurrence=1)
    search_tpl["searchBean"]["searchProperties"]["simple"]["value"] = bare_numero
    consulta = rest.call(
        "2.empenho-consulta", "POST", "empenho-consulta/listAll", json_body=search_tpl
    )
    rows = consulta.get("rows") or []
    empenho = next((row for row in rows if row.get("numero") == numero_int), None)
    if empenho is None:
        raise RuntimeError(
            f"empenho {empenho_numero!r} não encontrado (rows={[r.get('numero') for r in rows]})"
        )
    result["empenho_id"] = empenho["id"]

    # -- 3. stepUm/serverActions (EMPENHO_KEY) -> REPLACE_PROPERTY (auto-fill)
    stepum_pojo = _template(records, "POST", "stepUm/serverActions")["pojo"]
    stepum_pojo = copy.deepcopy(stepum_pojo)
    stepum_pojo["empenho"] = empenho
    stepum_pojo["data"] = data_iso
    stepum_pojo["data_fmt"] = data_br
    stepum_pojo["valor"] = None
    server_actions = rest.call(
        "3.serverActions",
        "POST",
        "empenhoLiquidacao/wizard/stepUm/serverActions",
        json_body={
            "key": "EMPENHO_KEY",
            "pojo": stepum_pojo,
            "params": {"selectKey": "empenho", "key": "EMPENHO_KEY"},
        },
    )
    # O servidor devolve as ações que o front aplicaria (conta bancária, contas de
    # contabilização, objetoResumido, flags de incorporação...). Aplica no pojo.
    _apply_replace_properties(stepum_pojo, server_actions)
    # O usuário informa o Valor (parcela) após o auto-fill.
    stepum_pojo["valor"] = valor_num
    stepum_pojo["valor_fmt"] = valor_fmt

    # -- 4. stepUm/wizard/step/validate -> grava passo 1 no rascunho --------
    validate_wrapper = _template(records, "POST", "stepUm/wizard/step/validate")
    validate_wrapper = copy.deepcopy(validate_wrapper)
    validate_wrapper["id"] = internal_id
    validate_wrapper["subtitle"] = valor_fmt
    validate_wrapper["pojo"] = stepum_pojo
    if isinstance(validate_wrapper.get("params"), dict):
        sp = validate_wrapper["params"].get("stateParams", {})
        sp["alias"] = alias
        inner = sp.get("params")
        if isinstance(inner, dict):
            inner["parent"] = internal_id
    rest.call(
        "4.validate",
        "POST",
        "empenhoLiquidacao/wizard/stepUm/wizard/step/validate",
        json_body=validate_wrapper,
    )

    # -- 5. disable-steps (body = internalId cru) --------------------------
    rest.call(
        "5.disable-steps",
        "POST",
        "empenhoLiquidacao/wizard/disable-steps",
        json_body=internal_id,
    )

    # -- 6. stepTres/form -> idPessoaEmpenho, valorEmpenho ------------------
    step3_form = rest.call(
        "6.stepTres/form",
        "POST",
        "empenhoLiquidacao/wizard/stepTres/form",
        json_body={"parent": internal_id, "mode": "EDIT"},
    )
    step3_pojo = step3_form["pojo"]
    result["idPessoaEmpenho"] = step3_pojo.get("idPessoaEmpenho")

    # -- 7. stepTres/documento/draft -> draftTaskId ------------------------
    draft = rest.call(
        "7.documento/draft",
        "POST",
        "empenhoLiquidacao/wizard/stepTres/documento/draft",
        json_body={"cargaInicial": True, "jsonParent": json.dumps(step3_pojo)},
    )
    draft_task_id = draft["draftTaskId"]
    result["draftTaskId"] = draft_task_id

    # -- 8. documentofiscal/diversos/form -> template do Diversos ----------
    diversos_form = rest.call(
        "8.diversos/form",
        "POST",
        "documentofiscal/diversos/form",
        json_body={
            "mode": "EDIT",
            "values": {
                "acao": "documentoFiscalDefaultValues",
                "pessoaId": step3_pojo.get("idPessoaEmpenho"),
                "valor": valor_num,
            },
        },
    )
    diversos = copy.deepcopy(diversos_form["pojo"])
    diversos["numero"] = diversos_numero
    diversos["emissao"] = data_iso
    diversos["valor"] = valor_num
    diversos["valor_fmt"] = f"R$ {valor_fmt}"
    diversos["valorTable"] = valor_num
    diversos["valorTable_fmt"] = valor_fmt

    # -- 9. documentofiscal/diversos/save -> Diversos salvo (novo id) ------
    diversos_saved = rest.call(
        "9.diversos/save",
        "POST",
        "documentofiscal/diversos/save",
        json_body=diversos,
    )
    saved_value = diversos_saved.get("value") if isinstance(diversos_saved, dict) else None
    if not saved_value or not saved_value.get("id"):
        raise RuntimeError(f"diversos/save não retornou id: {str(diversos_saved)[:400]}")
    result["diversos_id"] = saved_value["id"]

    # -- 10. stepTres/documento/merge -> anexa o Diversos ao rascunho ------
    merge_parent = dict(step3_pojo)
    merge_parent["draftTaskId"] = draft_task_id
    merge_parent["valor"] = 0
    merge = rest.call(
        "10.documento/merge",
        "POST",
        "empenhoLiquidacao/wizard/stepTres/documento/merge",
        json_body={
            "webDraftPojo": draft,
            "jsonParent": json.dumps(merge_parent),
            "values": [saved_value],
        },
    )
    result["merge_size"] = merge.get("size") if isinstance(merge, dict) else None

    # -- 11. stepTres/wizard/step/add -> finaliza passo 3 ------------------
    add_wrapper = copy.deepcopy(
        _template(records, "POST", "stepTres/wizard/step/add")
    )
    add_wrapper["id"] = internal_id
    add_wrapper["subtitle"] = valor_fmt
    add_pojo = dict(step3_pojo)
    add_pojo["draftTaskId"] = draft_task_id
    add_pojo["valor"] = valor_num
    add_wrapper["pojo"] = add_pojo
    if isinstance(add_wrapper.get("params"), dict):
        sp = add_wrapper["params"].get("stateParams", {})
        sp["alias"] = alias
        inner = sp.get("params")
        if isinstance(inner, dict):
            inner["parent"] = internal_id
    rest.call(
        "11.step/add",
        "POST",
        "empenhoLiquidacao/wizard/stepTres/wizard/step/add",
        json_body=add_wrapper,
    )

    # -- 12. wizard/save -> COMMIT (só isto persiste) ----------------------
    if commit:
        save_result = rest.call(
            "12.wizard/save",
            "POST",
            "empenhoLiquidacao/wizard/save",
            json_body={"internalId": internal_id, "step": 2},
        )
        result["committed"] = True
        result["save_result"] = save_result
    else:
        result["committed"] = False
        result["note"] = "commit=False — rascunho montado, passo 12 (save) NÃO chamado."

    return result
