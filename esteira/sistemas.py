import asyncio
import hashlib
from urllib.parse import quote

import httpx

from .contrato import Acesso
from .registro import Registro

RETENTATIVAS = 8


class Sistemas:
    def __init__(
        self, cliente: httpx.AsyncClient, registro: Registro, pedido_id: str
    ) -> None:
        self.cliente = cliente
        self.registro = registro
        self.pedido_id = pedido_id

    async def chamar(self, metodo: str, caminho: str, **opcoes) -> httpx.Response:
        detalhe = {
            "sistema": caminho.split("/")[1],
            "metodo": metodo,
            "recurso": caminho,
        }
        if "params" in opcoes:
            detalhe["parametros"] = opcoes["params"]
        if "json" in opcoes:
            detalhe["corpo"] = opcoes["json"]
        try:
            resposta = await self.cliente.request(metodo, caminho, **opcoes)
        except httpx.TransportError as erro:
            self.registro.evento(
                self.pedido_id,
                "chamada_sistema",
                {**detalhe, "resultado": type(erro).__name__},
            )
            raise
        self.registro.evento(
            self.pedido_id,
            "chamada_sistema",
            {**detalhe, "resultado": resposta.status_code},
        )
        return resposta

    async def repetir(
        self, metodo: str, caminho: str, aceitos: set[int], **opcoes
    ) -> httpx.Response:
        for tentativa in range(RETENTATIVAS):
            try:
                resposta = await self.chamar(metodo, caminho, **opcoes)
            except httpx.TransportError:
                if tentativa == RETENTATIVAS - 1:
                    raise
            else:
                if resposta.status_code in aceitos:
                    return resposta
                if resposta.status_code < 500 or tentativa == RETENTATIVAS - 1:
                    resposta.raise_for_status()
                    raise RuntimeError(f"Status inesperado em {metodo} {caminho}")
            await asyncio.sleep(min(0.15 * 2**tentativa, 1))
        raise AssertionError("Política de retentativa sem tentativas")

    async def listar_papeis(self, email: str) -> list[dict]:
        resposta = await self.repetir(
            "GET", "/nuvem/papeis", {200}, params={"email": email}
        )
        return resposta.json()["atribuicoes"]

    async def atribuir_papel(self, email: str, papel: str) -> None:
        for tentativa in range(RETENTATIVAS):
            if any(item["papel"] == papel for item in await self.listar_papeis(email)):
                return
            try:
                resposta = await self.chamar(
                    "POST", "/nuvem/papeis", json={"email": email, "papel": papel}
                )
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
                # A tentativa falhou antes do envio.
                pass
            except httpx.TransportError:
                # Sem chave de idempotência, um envio ambíguo só pode ser confirmado por leitura.
                for _ in range(RETENTATIVAS):
                    if any(
                        item["papel"] == papel
                        for item in await self.listar_papeis(email)
                    ):
                        return
                    await asyncio.sleep(0.25)
                raise
            else:
                if resposta.status_code == 201:
                    return
                if resposta.status_code == 504:
                    # O simulador pode ter gravado antes do 504. Confira o efeito antes de repetir.
                    if any(
                        item["papel"] == papel
                        for item in await self.listar_papeis(email)
                    ):
                        return
                elif resposta.status_code != 503:
                    resposta.raise_for_status()
                    raise RuntimeError("Status inesperado na atribuição de papel")
            await asyncio.sleep(min(0.15 * 2**tentativa, 1))
        raise RuntimeError(
            f"Nuvem: não foi possível confirmar a atribuição do papel {papel}"
        )

    async def criar(self, acesso: Acesso, email: str) -> None:
        recurso = quote(acesso.recurso, safe="")
        identificador = quote(email, safe="")
        match acesso.sistema:
            case "email":
                await self.repetir(
                    "POST", "/email/contas", {201, 409}, json={"email": email}
                )
            case "github":
                await self.repetir(
                    "PUT", f"/github/times/{recurso}/membros/{identificador}", {200}
                )
            case "chat":
                caminho = f"/chat/canais/{recurso}/membros"
                estado = (await self.repetir("GET", caminho, {200})).json()
                if not any(item["email"] == email for item in estado["registros"]):
                    chave = hashlib.sha256(
                        f"{self.pedido_id}:{acesso.recurso}:{email}".encode()
                    ).hexdigest()
                    await self.repetir(
                        "POST",
                        caminho,
                        {200, 201},
                        json={"email": email},
                        headers={"Idempotency-Key": chave},
                    )
            case "nuvem":
                await self.atribuir_papel(email, acesso.recurso)
        self.registro.efeito(self.pedido_id, "criar", acesso)

    async def revogar(self, acesso: Acesso, email: str) -> None:
        recurso = quote(acesso.recurso, safe="")
        identificador = quote(email, safe="")
        match acesso.sistema:
            case "email":
                contas = (await self.repetir("GET", "/email/contas", {200})).json()[
                    "contas"
                ]
                if email not in contas:
                    return
                await self.repetir(
                    "DELETE", f"/email/contas/{identificador}", {204, 404}
                )
            case "github":
                caminho = f"/github/times/{recurso}/membros"
                membros = (await self.repetir("GET", caminho, {200})).json()["membros"]
                if email not in membros:
                    return
                await self.repetir("DELETE", f"{caminho}/{identificador}", {204})
            case "chat":
                caminho = f"/chat/canais/{recurso}/membros"
                registros = (await self.repetir("GET", caminho, {200})).json()[
                    "registros"
                ]
                if not any(item["email"] == email for item in registros):
                    return
                await self.repetir("DELETE", f"{caminho}/{identificador}", {204})
            case "nuvem":
                raise ValueError(
                    "A revogação na nuvem usa os IDs retornados pelo sistema"
                )
        self.registro.efeito(self.pedido_id, "revogar", acesso)

    async def revogar_nuvem(self, email: str) -> None:
        for item in await self.listar_papeis(email):
            identificador = quote(item["id"], safe="")
            await self.repetir("DELETE", f"/nuvem/papeis/{identificador}", {204, 404})
            self.registro.efeito(
                self.pedido_id,
                "revogar",
                Acesso(sistema="nuvem", recurso=item["papel"]),
            )
