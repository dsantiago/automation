"""Fachada (Fase A do desacoplamento): reexporta os helpers já provados de
create_inex / create_processo / create_convenio. Nenhum código é copiado —
reimportar garante comportamento byte-idêntico (os seletores AngularJS são
frágeis e hard-won). Na Fase B os corpos migram para cá.
"""
import src.create_inex as _ci
import src.create_processo as _cp
from src.create_convenio import dismiss_blocking_dialogs  # noqa: F401

# --- Solicitação (create_inex) ---
from src.create_inex import (  # noqa: F401
    COMPRAS_BASE,
    wait_ready,
    wait_modal,
    wait_modal_gone,
    wait_no_modal,
    confirm_atencao_if_present,
    build_descricao,
    complemento,
    open_table,
    open_new_compra,
    click_proximo,
    fill_step1,
    add_item,
    add_despesa,
    gerar_and_verify,
    liberar_solicitacao,
    _click_liberar,
    _find_nao_liberada_id,
    _read_solic_numero,
    _current_record_id,
    abandon_dirty_form,
)

# --- Processo / Inexigibilidade (create_processo) ---
from src.create_processo import (  # noqa: F401
    open_processos_table,
    open_new_inexigibilidade,
    fill_edital,
    fill_execucao,
    gerar_itens,
    gerar_processo,
    documentos_exigidos,
    participantes,
    textos,
    configuracoes,
    liberar_processo,
    publicar,
    find_existing_processo,
    complete_processo,
)


def apply_config(cfg) -> None:
    """Empurra os valores do Cfg para os globais dos módulos legados (TEST_PREFIX,
    CENTRO_CUSTO, RESPONSAVEL_JURIDICO, …). Necessário uma vez por processo worker
    (o multiprocessing 'spawn' reimporta os módulos com os defaults)."""
    _ci._apply_config(cfg.raw)
    _cp._apply_proc_config(cfg.raw, cfg.test_prefix)
