import logging
import threading
from typing import Any, Dict, List, Optional
import uuid

from psycopg2.extras import Json

from app.services.vector_db import get_db_connection

logger = logging.getLogger(__name__)

DEFAULT_PLAYBOOKS: List[Dict[str, Any]] = [
    {
        "id": str(uuid.uuid5(uuid.NAMESPACE_URL, "playbook://contratos-consultivo")),
        "nome": "Playbook Padrão — Contratos e Consultivo",
        "area": "Contratos e Consultivo",
        "descricao": "Regras gerais de proteção contratual, multas, foro e LGPD.",
        "regras": [
            "Multa moratória limitada a 2% e multa compensatória acima de 10% deve ser sinalizada como risco alto.",
            "Eleição de foro fora do domicílio do escritório/cliente ou arbitragem sem teto de custas é risco extremo.",
            "Exigir cláusula explícita de confidencialidade e conformidade com a LGPD (Lei 13.709/2018).",
            "Rejeitar renovação automática silenciosa sem aviso prévio mínimo de 30 dias.",
        ],
    },
    {
        "id": str(uuid.uuid5(uuid.NAMESPACE_URL, "playbook://societario-ma")),
        "nome": "Playbook — Direito Societário e M&A",
        "area": "Direito Societário e M&A",
        "descricao": "Governança societária, quórum, tag/drag along, não concorrência e indenização.",
        "regras": [
            "Verificar coerência entre quórum de deliberação e Lei das S.A. / Código Civil.",
            "Sinalizar cláusulas de non-compete sem delimitação temporal, territorial e de objeto.",
            "Conferir cap de responsabilidade, cesta (basket) e prazo de sobrevivência de declarações e garantias.",
        ],
    },
    {
        "id": str(uuid.uuid5(uuid.NAMESPACE_URL, "playbook://imobiliario-rural")),
        "nome": "Playbook — Direito Imobiliário e Rural",
        "area": "Direito Imobiliário e Rural",
        "descricao": "Matrícula, evicção, posse, ITR/CCIR e garantias reais.",
        "regras": [
            "Exigir menção expressa ao número da matrícula e cartório competente.",
            "Sinalizar renúncia à responsabilidade pela evicção ou vícios redibitórios.",
            "Verificar obrigações ambientais, CAR, ITR e eventuais ônus reais gravados.",
        ],
    },
    {
        "id": str(uuid.uuid5(uuid.NAMESPACE_URL, "playbook://trabalhista")),
        "nome": "Playbook — Trabalhista",
        "area": "Trabalhista",
        "descricao": "Conformidade CLT, pejotização e terceirização.",
        "regras": [
            "Alertar sobre redação que caracterize subordinação direta e habitualidade em contrato PJ.",
            "Sinalizar cláusulas que transfiram risco trabalhista sem direito de regresso claro.",
        ],
    },
]

_pb_lock = threading.Lock()
_MEM_PLAYBOOKS: Dict[str, Dict[str, Any]] = {pb["area"]: dict(pb) for pb in DEFAULT_PLAYBOOKS}


def inicializar_tabela_playbooks() -> None:
    """Cria a tabela playbooks_juridicos no PostgreSQL e semeia os playbooks padrão."""
    try:
        with get_db_connection(register_pgvector=False) as conn:
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS playbooks_juridicos (
                        id UUID PRIMARY KEY,
                        nome TEXT NOT NULL,
                        area TEXT UNIQUE NOT NULL,
                        descricao TEXT NOT NULL DEFAULT '',
                        regras JSONB NOT NULL DEFAULT '[]'::jsonb,
                        atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );
                    """
                )
                cur.execute("SELECT COUNT(*) FROM playbooks_juridicos;")
                if cur.fetchone()[0] == 0:
                    for pb in DEFAULT_PLAYBOOKS:
                        cur.execute(
                            """
                            INSERT INTO playbooks_juridicos (id, nome, area, descricao, regras)
                            VALUES (%s, %s, %s, %s, %s)
                            ON CONFLICT (area) DO NOTHING;
                            """,
                            (pb["id"], pb["nome"], pb["area"], pb["descricao"], Json(pb["regras"])),
                        )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                cur.close()
    except Exception as exc:
        logger.warning("Playbooks operando em memória (PostgreSQL indisponível): %s", exc)


def listar_playbooks(area: Optional[str] = None) -> List[Dict[str, Any]]:
    try:
        with get_db_connection(register_pgvector=False) as conn:
            cur = conn.cursor()
            try:
                if area:
                    cur.execute(
                        """
                        SELECT id::text, nome, area, descricao, regras
                        FROM playbooks_juridicos
                        WHERE area = %s
                        ORDER BY area ASC;
                        """,
                        (area,),
                    )
                else:
                    cur.execute(
                        """
                        SELECT id::text, nome, area, descricao, regras
                        FROM playbooks_juridicos
                        ORDER BY area ASC;
                        """
                    )
                rows = cur.fetchall()
                return [
                    {
                        "id": r[0],
                        "nome": r[1],
                        "area": r[2],
                        "descricao": r[3],
                        "regras": r[4] or [],
                    }
                    for r in rows
                ]
            finally:
                cur.close()
    except Exception:
        with _pb_lock:
            itens = list(_MEM_PLAYBOOKS.values())
        if area:
            itens = [p for p in itens if p["area"].lower() == area.lower()]
        return sorted(itens, key=lambda x: x["area"])


def obter_playbook_por_area(area: Optional[str]) -> Optional[Dict[str, Any]]:
    if not area:
        return None
    encontrados = listar_playbooks(area=area)
    return encontrados[0] if encontrados else None


def salvar_playbook(
    nome: str,
    area: str,
    descricao: str,
    regras: List[str],
) -> Dict[str, Any]:
    pb_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"playbook://{area.lower().strip()}"))
    registro = {
        "id": pb_id,
        "nome": nome.strip(),
        "area": area.strip(),
        "descricao": descricao.strip(),
        "regras": [r.strip() for r in regras if r and r.strip()],
    }

    with _pb_lock:
        _MEM_PLAYBOOKS[registro["area"]] = dict(registro)

    try:
        with get_db_connection(register_pgvector=False) as conn:
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    INSERT INTO playbooks_juridicos (id, nome, area, descricao, regras)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (area) DO UPDATE
                    SET nome = EXCLUDED.nome,
                        descricao = EXCLUDED.descricao,
                        regras = EXCLUDED.regras,
                        atualizado_em = NOW();
                    """,
                    (pb_id, registro["nome"], registro["area"], registro["descricao"], Json(registro["regras"])),
                )
                conn.commit()
            except Exception:
                conn.rollback()
            finally:
                cur.close()
    except Exception:
        pass

    return registro


def formatar_regras_para_prompt(playbook: Optional[Dict[str, Any]]) -> str:
    if not playbook or not playbook.get("regras"):
        return ""
    linhas = "\n".join(f"- {regra}" for regra in playbook["regras"])
    return (
        f"\nDIRETRIZES DO PLAYBOOK DO ESCRITÓRIO ({playbook['nome']} — {playbook['area']}):\n"
        f"{linhas}\n"
    )
