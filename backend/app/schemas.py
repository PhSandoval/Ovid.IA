from datetime import date
from typing import Any, Dict, List, Literal, Optional, Union
from pydantic import BaseModel


class AlertaRisco(BaseModel):
    """Modelo que representa um alerta de risco encontrado em uma cláusula."""
    nivel_risco: str
    categoria: Literal["RISCO JURÍDICO", "ERRO ORTOGRÁFICO/GRAMATICAL", "AMBIGUIDADE TEXTUAL"]
    clausula: str
    descricao_risco: str
    recomendacao: str
    pagina: Optional[int] = None
    trecho_literal: Optional[str] = None
    verificado_no_texto: Optional[bool] = None


class ResumoAuditoria(BaseModel):
    """Modelo que consolida todos os alertas de um documento analisado."""
    nome_arquivo: str
    nivel_risco_geral: str
    total_alertas: int
    alertas: List[AlertaRisco]
    total_paginas: Optional[int] = None
    paginas_escaneadas: List[int] = []


class DocumentoIndexacao(BaseModel):
    """Modelo para enviar um documento para indexação no motor RAG."""
    texto: str
    metadados: Dict[str, Any] = {}


class QueryBusca(BaseModel):
    """Modelo de requisição para busca híbrida no PostgreSQL + pgvector."""
    query: str
    limite: int = 3
    filtros_metadados: Optional[Dict[str, Any]] = None
    hibrida: bool = True


class ResultadoBusca(BaseModel):
    """Modelo para retornar um resultado de busca semântica/híbrida."""
    texto_recuperado: str
    score: float
    metadados: Dict[str, Any]


class RespostaBuscaRAG(BaseModel):
    """Modelo para retornar a resposta final do LLM com base no RAG."""
    resposta_ia: str
    fontes: List[ResultadoBusca]


# --- SPRINT 3 SCHEMAS ---


class ResumoAutos(BaseModel):
    """Modelo para extração estruturada de dados de uma petição inicial ou autos."""
    parte_autora: str
    parte_re: str
    valor_causa: Union[float, str]
    natureza_acao: str
    sintese_fatos: str
    proximo_prazo: str


class RequisicaoRedacao(BaseModel):
    """Modelo para a requisição de geração de nova peça jurídica (estilometria)."""
    fatos_brutos: str
    tipo_peca: str
    tom_desejado: str = "Formal Jurídico"


class RespostaRedacao(BaseModel):
    """Modelo para o retorno da peça redigida pela IA."""
    texto_gerado: str


class RequisicaoPadronizacao(BaseModel):
    """Modelo de requisição para o módulo RAG Small-to-Big + QA Disjuntor."""
    fatos_brutos: str
    tipo_peca: str
    tom_desejado: str = "Formal Jurídico"
    categoria: Optional[str] = None
    usar_padrao_ouro: bool = True


class RelatorioQA(BaseModel):
    """Relatório de auditoria determinística e semântica (LLM-as-a-Judge)."""
    status: str
    tentativas: int
    pontuacao: int
    alertas_pendentes: List[str]
    historico_tentativas: List[Dict[str, Any]]


class RespostaPadronizacao(BaseModel):
    """Resposta completa da padronização de peças jurídicas."""
    texto_gerado: str
    origem_padrao_ouro: str
    documento_referencia: Optional[str] = None
    relatorio_qa: RelatorioQA


# --- SPRINT 4 SCHEMAS ---


class PublicacaoDO(BaseModel):
    texto_publicacao: str
    data_publicacao: date


class AlertaPrazo(BaseModel):
    numero_processo: str
    tipo_ato_judicial: str
    dias_prazo: int
    data_fatal: str
    criticidade: str


class ResultadoTriagem(BaseModel):
    alertas: List[AlertaPrazo]


# --- ENTERPRISE SCHEMAS (Auth, Playbooks & Jobs) ---


class RequisicaoLogin(BaseModel):
    email: str
    senha: str


class RespostaLogin(BaseModel):
    access_token: str
    token_type: str = "bearer"
    usuario: Dict[str, Any]


class RequisicaoCriarUsuario(BaseModel):
    email: str
    nome: str
    senha: str
    perfil: Literal["admin", "advogado", "auditor"] = "advogado"


class RequisicaoPlaybook(BaseModel):
    nome: str
    area: str
    descricao: str = ""
    regras: List[str]


class RespostaJob(BaseModel):
    id: str
    tipo: str
    usuario_email: str
    nome_arquivo: Optional[str] = None
    status: str
    progresso: int
    etapa_atual: str
    resultado: Optional[Dict[str, Any]] = None
    erro: Optional[str] = None
    criado_em: str
    atualizado_em: str
