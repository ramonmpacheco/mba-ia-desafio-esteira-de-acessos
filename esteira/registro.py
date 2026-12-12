import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .contrato import Acesso, Acessos, EstadoPedido


class Registro:
    def __init__(self, caminho: Path) -> None:
        self.caminho = caminho
        caminho.parent.mkdir(parents=True, exist_ok=True)
        with self.conexao() as db:
            db.executescript("""
                PRAGMA journal_mode = WAL;
                CREATE TABLE IF NOT EXISTS pedidos (
                    id TEXT PRIMARY KEY, estado TEXT, invocacao TEXT
                );
                CREATE TABLE IF NOT EXISTS trilha (
                    seq INTEGER PRIMARY KEY, pedido_id TEXT NOT NULL,
                    horario TEXT NOT NULL, etapa TEXT NOT NULL, detalhe TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS efeitos (
                    seq INTEGER PRIMARY KEY, pedido_id TEXT NOT NULL, acao TEXT NOT NULL,
                    sistema TEXT NOT NULL, recurso TEXT NOT NULL,
                    UNIQUE (pedido_id, acao, sistema, recurso)
                );
            """)

    @contextmanager
    def conexao(self):
        db = sqlite3.connect(self.caminho)
        try:
            with db:
                yield db
        finally:
            db.close()

    def abrir(self, pedido_id: str) -> None:
        with self.conexao() as db:
            db.execute("INSERT INTO pedidos(id) VALUES (?)", (pedido_id,))

    def salvar(self, estado: EstadoPedido, invocacao: str | None = None) -> None:
        with self.conexao() as db:
            db.execute(
                "UPDATE pedidos SET estado = ?, invocacao = ? WHERE id = ?",
                (estado.model_dump_json(), invocacao, estado.pedido_id),
            )

    def pedido(self, pedido_id: str) -> tuple[EstadoPedido, str | None] | None:
        with self.conexao() as db:
            linha = db.execute(
                "SELECT estado, invocacao FROM pedidos WHERE id = ?", (pedido_id,)
            ).fetchone()
        if linha and linha[0] is not None:
            return EstadoPedido.model_validate_json(linha[0]), linha[1]
        return None

    def evento(self, pedido_id: str, etapa: str, detalhe: dict) -> None:
        with self.conexao() as db:
            db.execute(
                "INSERT INTO trilha(pedido_id, horario, etapa, detalhe) VALUES (?, ?, ?, ?)",
                (
                    pedido_id,
                    datetime.now(UTC).isoformat(),
                    etapa,
                    json.dumps(detalhe, ensure_ascii=False),
                ),
            )

    def trilha(self, pedido_id: str) -> list[dict]:
        with self.conexao() as db:
            linhas = db.execute(
                "SELECT horario, etapa, detalhe FROM trilha WHERE pedido_id = ? ORDER BY seq",
                (pedido_id,),
            ).fetchall()
        return [
            {"horario": hora, "etapa": etapa, "detalhe": json.loads(detalhe)}
            for hora, etapa, detalhe in linhas
        ]

    def efeito(self, pedido_id: str, acao: str, acesso: Acesso) -> None:
        with self.conexao() as db:
            db.execute(
                "INSERT OR IGNORE INTO efeitos(pedido_id, acao, sistema, recurso) VALUES (?, ?, ?, ?)",
                (pedido_id, acao, acesso.sistema, acesso.recurso),
            )

    def acessos(self, pedido_id: str) -> Acessos:
        with self.conexao() as db:
            linhas = db.execute(
                "SELECT acao, sistema, recurso FROM efeitos WHERE pedido_id = ? ORDER BY seq",
                (pedido_id,),
            ).fetchall()
        retorno = Acessos()
        for acao, sistema, recurso in linhas:
            grupo = retorno.criados if acao == "criar" else retorno.revogados
            grupo.append(Acesso(sistema=sistema, recurso=recurso))
        return retorno
