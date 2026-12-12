import asyncio
from collections.abc import Awaitable, Callable

import httpx
from google.adk import Context, Workflow
from google.adk.events import RequestInput
from google.adk.workflow import node

from . import diretorio
from .contrato import Acesso, DecisaoGestor, Pedido, TextoRH
from .politica import Politica
from .registro import Registro
from .sistemas import Sistemas

SYSTEMS = ("email", "github", "chat", "nuvem")


def montar_workflow(
    extrator: Callable[[dict], Awaitable[dict]],
    url_diretorio: str,
    politica: Politica,
    cliente: httpx.AsyncClient,
    registro: Registro,
) -> Workflow:
    @node
    async def extrair_pedido(ctx: Context, node_input: dict) -> dict:
        pedido = Pedido.model_validate(await extrator(node_input)).model_dump()
        registro.evento(ctx.session.id, "pedido_extraido", pedido)
        return pedido

    @node
    async def consultar_diretorio(ctx: Context, node_input: dict) -> dict:
        resultado = await diretorio.validar(url_diretorio, node_input)
        if "pedido" in resultado:
            registro.evento(ctx.session.id, "pedido_validado", resultado["pedido"])
        return resultado

    @node(rerun_on_resume=False)
    def aguardar_rh(node_input: dict):
        yield RequestInput(
            message=node_input["pergunta"],
            payload={"tipo": "dado_faltante", "pedido": node_input["pedido"]},
            response_schema=TextoRH,
        )

    @node
    def aplicar_politica(node_input: dict) -> dict:
        pedido = node_input["pedido"]
        if pedido["tipo"] == "desligamento":
            revogacoes = politica.desligamento(node_input["email"])
            return {
                "comuns": [item.model_dump() for item in revogacoes],
                "sensiveis": [],
            }
        comuns, sensiveis = politica.admissao(
            node_input["email"], pedido["time"], pedido["nivel"]
        )
        return {
            "comuns": [item.model_dump() for item in comuns],
            "sensiveis": [item.model_dump() for item in sensiveis],
        }

    @node(rerun_on_resume=False)
    def aguardar_gestor(node_input: dict):
        gestor = node_input["gestor"]
        yield RequestInput(
            message=f"Aguardando {gestor['nome']} aprovar os acessos sensíveis.",
            payload={**node_input, "tipo": "aprovacao"},
            response_schema=DecisaoGestor,
        )

    @node
    async def operar_sistema(ctx: Context, node_input: dict) -> str:
        sistema, acao, email = (
            node_input[chave] for chave in ("sistema", "acao", "email")
        )
        integracao = Sistemas(cliente, registro, ctx.session.id)
        if acao == "revogar" and sistema == "nuvem":
            await integracao.revogar_nuvem(email)
            return sistema
        operacao = integracao.criar if acao == "criar" else integracao.revogar
        for item in node_input["acessos"]:
            await operacao(Acesso.model_validate(item), email)
        return sistema

    @node(rerun_on_resume=True)
    async def operar_em_paralelo(ctx: Context, node_input: dict) -> list[str]:
        ramos = [
            ctx.run_node(
                operar_sistema,
                {
                    **node_input,
                    "sistema": sistema,
                    "acessos": [
                        item
                        for item in node_input["acessos"]
                        if item["sistema"] == sistema
                    ],
                },
                run_id=sistema,
                use_sub_branch=True,
            )
            for sistema in SYSTEMS
        ]
        resultados = await asyncio.gather(*ramos, return_exceptions=True)
        for resultado in resultados:
            if isinstance(resultado, BaseException):
                raise resultado
        return resultados

    @node(rerun_on_resume=True)
    async def processar_pedido(ctx: Context, node_input) -> dict | None:
        texto = "".join(part.text or "" for part in node_input.parts or [])
        contexto = {"texto_inicial": texto, "esclarecimentos": []}
        rodada = 0
        while True:
            pedido = await ctx.run_node(
                extrair_pedido, contexto, run_id=f"extracao-{rodada}"
            )
            validado = await ctx.run_node(
                consultar_diretorio, pedido, run_id=f"diretorio-{rodada}"
            )
            if "pedido" in validado:
                break
            resposta = await ctx.run_node(
                aguardar_rh,
                {"pergunta": validado["pergunta"], "pedido": pedido},
                run_id=f"pergunta-{rodada}",
            )
            if resposta is None:
                return None
            contexto = {
                **contexto,
                "esclarecimentos": [
                    *contexto["esclarecimentos"],
                    {
                        "pergunta": validado["pergunta"],
                        **TextoRH.model_validate(resposta).model_dump(),
                    },
                ],
            }
            rodada += 1

        plano = await ctx.run_node(aplicar_politica, validado, run_id="politica")
        acao = "criar" if validado["pedido"]["tipo"] == "admissao" else "revogar"
        await ctx.run_node(
            operar_em_paralelo,
            {"email": validado["email"], "acao": acao, "acessos": plano["comuns"]},
            run_id="acessos-comuns",
        )
        if plano["sensiveis"]:
            decisao = await ctx.run_node(
                aguardar_gestor,
                {
                    "pedido": validado["pedido"],
                    "gestor": validado["gestor"],
                    "acessos_sensiveis": plano["sensiveis"],
                },
                run_id="aprovacao",
            )
            if decisao is None:
                return None
            if DecisaoGestor.model_validate(decisao).aprovado:
                await ctx.run_node(
                    operar_em_paralelo,
                    {
                        "email": validado["email"],
                        "acao": "criar",
                        "acessos": plano["sensiveis"],
                    },
                    run_id="acessos-sensiveis",
                )
        return {"pedido": validado["pedido"]}

    return Workflow(name="esteira_nimbus", edges=[("START", processar_pedido)])
