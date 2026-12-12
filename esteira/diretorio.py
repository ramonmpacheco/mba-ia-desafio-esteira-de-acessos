import json
from contextlib import asynccontextmanager

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from .contrato import Pedido
from .politica import email_corporativo, normalizar


@asynccontextmanager
async def conectar(url: str):
    async with (
        streamable_http_client(url) as (leitura, escrita, _),
        ClientSession(leitura, escrita) as sessao,
    ):
        await sessao.initialize()
        yield sessao


async def consultar(sessao: ClientSession, ferramenta: str, **argumentos) -> dict:
    resultado = await sessao.call_tool(ferramenta, argumentos)
    if resultado.isError:
        raise RuntimeError(f"Falha no diretório MCP: {ferramenta}")
    if resultado.structuredContent is not None:
        return resultado.structuredContent
    return json.loads(resultado.content[0].text)


def id_cargo(valor: str, cargos: list[dict]) -> str | None:
    informado = normalizar(valor)
    for cargo in cargos:
        nome = normalizar(cargo["nome"])
        feminino = nome.replace("engenheiro", "engenheira")
        if informado in (normalizar(cargo["id"]), nome, feminino):
            return cargo["id"]
    return None


async def validar(url: str, bruto: dict) -> dict:
    pedido = Pedido.model_validate(bruto)
    if not pedido.tipo:
        return {"pergunta": "O pedido é de admissão ou desligamento?"}
    if not pedido.pessoa:
        return {"pergunta": "Qual é o nome completo da pessoa?"}
    if pedido.tipo == "desligamento":
        async with conectar(url) as sessao:
            pessoa = await consultar(
                sessao, "consultar_colaborador", nome_ou_email=pedido.pessoa
            )
        if not pessoa.get("encontrado") or pessoa.get("situacao") != "ativo":
            return {
                "pergunta": "Qual é o nome completo ou e-mail de um colaborador ativo no diretório?"
            }
        return {
            "pedido": {"tipo": pedido.tipo, "pessoa": pessoa["nome"]},
            "email": pessoa["email"],
        }

    email = email_corporativo(pedido.pessoa)
    if not email:
        return {"pergunta": "Qual é o nome completo da pessoa a ser admitida?"}
    if not pedido.time:
        return {"pergunta": f"Qual é o time de {pedido.pessoa}?"}
    async with conectar(url) as sessao:
        time = await consultar(sessao, "consultar_time", nome_ou_id=pedido.time)
        if not time.get("encontrado"):
            return {
                "pergunta": f"O time informado não está no diretório. Qual é o time de {pedido.pessoa}?"
            }
        perfis = await consultar(sessao, "listar_cargos")

    cargo = id_cargo(pedido.cargo or "", perfis["cargos"])
    if cargo is None:
        return {"pergunta": f"Qual é o cargo de {pedido.pessoa} no diretório?"}
    nivel = normalizar(pedido.nivel or "")
    nivel = {"juniora": "junior", "plena": "pleno", "seniora": "senior"}.get(
        nivel, nivel
    )
    if nivel not in perfis["niveis"]:
        return {"pergunta": f"Qual é o nível de {pedido.pessoa} no diretório?"}
    return {
        "pedido": {
            **pedido.model_dump(),
            "time": time["id"],
            "cargo": cargo,
            "nivel": nivel,
        },
        "email": email,
        "gestor": time["gestor"],
    }
