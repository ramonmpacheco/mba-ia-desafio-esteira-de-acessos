import json
import unicodedata
from pathlib import Path

from .contrato import Acesso


def normalizar(texto: str) -> str:
    base = unicodedata.normalize("NFKD", texto.strip().casefold())
    return "".join(c for c in base if not unicodedata.combining(c))


def email_corporativo(nome: str) -> str | None:
    partes = [
        "".join(c for c in parte if c.isascii() and c.isalnum())
        for parte in normalizar(nome).split()
    ]
    partes = [parte for parte in partes if parte]
    if len(partes) < 2:
        return None
    return f"{partes[0]}.{partes[-1]}@nimbus.dev"


def recursos(bloco: dict, email: str) -> list[Acesso]:
    acessos = [Acesso(sistema="email", recurso=email)] if bloco.get("email") else []
    for chave, sistema in (
        ("times_github", "github"),
        ("canais", "chat"),
        ("papeis_nuvem", "nuvem"),
    ):
        acessos.extend(
            Acesso(sistema=sistema, recurso=item) for item in bloco.get(chave, [])
        )
    return acessos


class Politica:
    def __init__(self, caminho: Path) -> None:
        self._dados = json.loads(caminho.read_text(encoding="utf-8"))

    def admissao(
        self, email: str, time: str, nivel: str
    ) -> tuple[list[Acesso], list[Acesso]]:
        regra = self._dados
        previstos = self._combinar(
            email,
            [
                regra["todos"],
                regra["por_time"].get(time, {}),
                regra["por_nivel"].get(nivel, {}),
            ],
        )
        sensiveis = {
            (item.sistema, item.recurso) for item in recursos(regra["sensiveis"], email)
        }
        comuns, restritos = [], []
        for item in previstos:
            grupo = restritos if (item.sistema, item.recurso) in sensiveis else comuns
            grupo.append(item)
        return comuns, restritos

    def desligamento(self, email: str) -> list[Acesso]:
        regra = self._dados
        return self._combinar(
            email,
            [
                {"email": True},
                regra["todos"],
                *regra["por_time"].values(),
                *regra["por_nivel"].values(),
                regra["sensiveis"],
            ],
        )

    @staticmethod
    def _combinar(email: str, blocos: list[dict]) -> list[Acesso]:
        unicos = {}
        for bloco in blocos:
            for item in recursos(bloco, email):
                unicos[(item.sistema, item.recurso)] = item
        return list(unicos.values())
