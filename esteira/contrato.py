from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

Texto = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Sistema = Literal["email", "github", "chat", "nuvem"]


class AbrirPedido(BaseModel):
    texto: Texto


class TextoRH(BaseModel):
    model_config = ConfigDict(extra="forbid")
    texto: Texto


class DecisaoGestor(BaseModel):
    model_config = ConfigDict(extra="forbid")
    aprovado: StrictBool


class ResponderPendencia(BaseModel):
    pendencia_id: str
    resposta: TextoRH | DecisaoGestor


class Pedido(BaseModel):
    tipo: Literal["admissao", "desligamento"] | None = None
    pessoa: str | None = None
    time: str | None = None
    cargo: str | None = None
    nivel: str | None = None


class Acesso(BaseModel):
    sistema: Sistema
    recurso: str


class Gestor(BaseModel):
    id: str
    nome: str
    email: str


class Pendencia(BaseModel):
    id: str
    tipo: Literal["dado_faltante", "aprovacao"]
    mensagem: str
    gestor: Gestor | None = None
    acessos_sensiveis: list[Acesso] | None = None


class Acessos(BaseModel):
    criados: list[Acesso] = Field(default_factory=list)
    revogados: list[Acesso] = Field(default_factory=list)


class EstadoPedido(BaseModel):
    pedido_id: str
    situacao: Literal["aguardando_resposta", "concluido", "falhou"]
    pendencia: Pendencia | None = None
    pedido: Pedido | None = None
    acessos: Acessos = Field(default_factory=Acessos)
