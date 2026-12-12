import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from google.adk.apps import App, ResumabilityConfig
from google.adk.runners import Runner
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types

from .contrato import (
    AbrirPedido,
    EstadoPedido,
    Pedido,
    Pendencia,
    ResponderPendencia,
    TextoRH,
)
from .extracao import Extrator
from .politica import Politica
from .registro import Registro
from .workflow import montar_workflow

RAIZ = Path(__file__).resolve().parent.parent
APP = "nimbus_acessos"
USUARIO = "rh"
log = logging.getLogger(__name__)


class Execucao:
    def __init__(
        self, runner: Runner, sessoes: SqliteSessionService, registro: Registro
    ) -> None:
        self.runner = runner
        self.sessoes = sessoes
        self.registro = registro
        self.lock = asyncio.Lock()

    async def rodar(
        self,
        pedido_id: str,
        mensagem: types.Content,
        invocacao: str | None = None,
        pedido: Pedido | None = None,
    ) -> EstadoPedido:
        pendencia = None
        concluido = False
        falhou = False
        try:
            async for evento in self.runner.run_async(
                user_id=USUARIO,
                session_id=pedido_id,
                new_message=mensagem,
                invocation_id=invocacao,
            ):
                invocacao = evento.invocation_id
                if evento.error_code:
                    self.registro.evento(
                        pedido_id, "falha_execucao", {"tipo": evento.error_code}
                    )
                    falhou = True
                for chamada in evento.get_function_calls():
                    if chamada.name != "adk_request_input":
                        continue
                    argumentos = chamada.args or {}
                    payload = argumentos["payload"]
                    pedido = Pedido.model_validate(payload["pedido"])
                    pendencia = Pendencia.model_validate(
                        {**payload, "id": chamada.id, "mensagem": argumentos["message"]}
                    )
                if (
                    evento.node_info.name in {"consultar_diretorio", "processar_pedido"}
                    and evento.output
                    and "pedido" in evento.output
                ):
                    pedido = Pedido.model_validate(evento.output["pedido"])
                    concluido = evento.node_info.name == "processar_pedido"
        except Exception as erro:  # noqa: BLE001 - Falhas do ADK e dos serviços viram estado auditável.
            tipo = type(erro).__name__
            log.error("Falha ao executar pedido %s: %s", pedido_id, tipo)
            self.registro.evento(pedido_id, "falha_execucao", {"tipo": tipo})
            falhou = True
        if falhou:
            situacao = "falhou"
            pendencia = None
        elif pendencia:
            situacao = "aguardando_resposta"
            self.registro.evento(
                pedido_id, "pendencia", pendencia.model_dump(exclude_none=True)
            )
        elif concluido:
            situacao = "concluido"
        else:
            situacao = "falhou"
            self.registro.evento(
                pedido_id, "falha_execucao", {"tipo": "resultado_ausente"}
            )
        estado = EstadoPedido(
            pedido_id=pedido_id,
            situacao=situacao,
            pendencia=pendencia,
            pedido=pedido,
            acessos=self.registro.acessos(pedido_id),
        )
        self.registro.salvar(estado, invocacao if pendencia else None)
        return estado


def criar_app(extrator: Callable[[dict], Awaitable[dict]] | None = None) -> FastAPI:
    @asynccontextmanager
    async def ciclo_de_vida(app: FastAPI):
        load_dotenv(RAIZ / ".env")
        pasta_db = RAIZ / os.getenv("NIMBUS_DB_DIR", "var")
        registro = Registro(pasta_db / "pedidos.sqlite3")
        sessoes = SqliteSessionService(str(pasta_db / "adk.sqlite3"))
        leitor = extrator
        if leitor is None:
            leitor = Extrator(os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"))
        async with httpx.AsyncClient(
            base_url=os.getenv("NIMBUS_SISTEMAS_URL", "http://127.0.0.1:8100"),
            timeout=15,
        ) as cliente:
            workflow = montar_workflow(
                leitor,
                os.getenv("NIMBUS_DIRETORIO_URL", "http://127.0.0.1:8765/mcp"),
                Politica(RAIZ / "dados" / "politica.json"),
                cliente,
                registro,
            )
            runner = Runner(
                app=App(
                    name=APP,
                    root_agent=workflow,
                    resumability_config=ResumabilityConfig(is_resumable=True),
                ),
                session_service=sessoes,
            )
            app.state.execucao = Execucao(runner, sessoes, registro)
            try:
                yield
            finally:
                await runner.close()
                await sessoes.close()
                if isinstance(leitor, Extrator):
                    await leitor.runner.close()

    app = FastAPI(title="Esteira de acessos da Nimbus", lifespan=ciclo_de_vida)

    def obter(pedido_id: str) -> tuple[EstadoPedido, str | None]:
        encontrado = app.state.execucao.registro.pedido(pedido_id)
        if encontrado is None:
            raise HTTPException(404, "Pedido não encontrado")
        return encontrado

    @app.post("/pedidos", status_code=201)
    async def abrir(corpo: AbrirPedido) -> EstadoPedido:
        execucao = app.state.execucao
        async with execucao.lock:
            pedido_id = str(uuid4())
            await execucao.sessoes.create_session(
                app_name=APP, user_id=USUARIO, session_id=pedido_id
            )
            execucao.registro.abrir(pedido_id)
            mensagem = types.Content(role="user", parts=[types.Part(text=corpo.texto)])
            return await execucao.rodar(pedido_id, mensagem)

    @app.post("/pedidos/{pedido_id}/respostas")
    async def responder(pedido_id: str, corpo: ResponderPendencia) -> EstadoPedido:
        execucao = app.state.execucao
        async with execucao.lock:
            atual, invocacao = obter(pedido_id)
            pendencia = atual.pendencia
            if (
                pendencia is None
                or pendencia.id != corpo.pendencia_id
                or invocacao is None
            ):
                raise HTTPException(409, "O pedido não tem essa pendência")
            if (pendencia.tipo == "dado_faltante") != isinstance(
                corpo.resposta, TextoRH
            ):
                raise HTTPException(422, "Resposta incompatível com a pendência")
            dados = corpo.resposta.model_dump()
            execucao.registro.evento(
                pedido_id,
                "resposta_rh"
                if pendencia.tipo == "dado_faltante"
                else "decisao_gestor",
                {"pendencia_id": pendencia.id, **dados},
            )
            mensagem = types.Content(
                role="user",
                parts=[
                    types.Part(
                        function_response=types.FunctionResponse(
                            name="adk_request_input", id=pendencia.id, response=dados
                        )
                    )
                ],
            )
            return await execucao.rodar(pedido_id, mensagem, invocacao, atual.pedido)

    @app.get("/pedidos/{pedido_id}")
    async def consultar(pedido_id: str) -> EstadoPedido:
        return obter(pedido_id)[0]

    @app.get("/pedidos/{pedido_id}/trilha")
    async def trilha(pedido_id: str) -> list[dict]:
        obter(pedido_id)
        return app.state.execucao.registro.trilha(pedido_id)

    return app


def main() -> None:
    uvicorn.run(criar_app(), host="127.0.0.1", port=8000)
