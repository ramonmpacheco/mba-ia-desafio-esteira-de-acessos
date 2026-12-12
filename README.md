# Acesso na medida

A esteira da Nimbus recebe pedidos de admissão e desligamento em português. A API mantém as pendências e a auditoria de cada pedido em SQLite.

## Arquitetura

O [workflow do ADK](esteira/workflow.py) executa este grafo. Uma única chamada à API avança até a próxima pendência humana ou até o pedido terminar.

```mermaid
flowchart TD
    A[Pedido do RH] --> B[Extrair dados com Gemini]
    B --> C[Validar no diretório MCP]
    C -->|Ausente ou inválido| D[RequestInput ao RH]
    D --> B
    C -->|Válido| E[Aplicar política]
    E --> F[Operar em paralelo nos quatro sistemas]
    F --> G{Acessos sensíveis?}
    G -->|Sem pendência| K[Concluir]
    G -->|Sim| H[RequestInput ao gestor]
    H -->|Aprovado| J[Criar sensíveis em paralelo]
    H -->|Recusado| K
    J --> K
```

- `extrair_pedido` chama o agente `leitor_rh`, definido em [extracao.py](esteira/extracao.py). O schema aceita apenas tipo, pessoa, time, cargo e nível. O agente recebe o texto inicial e os esclarecimentos para preservar os dados já informados.
- `consultar_diretorio` valida os campos em [diretorio.py](esteira/diretorio.py), usando as ferramentas somente leitura do MCP. `aguardar_rh` para o fluxo até chegar um esclarecimento e a próxima rodada valida o pedido novamente.
- `aplicar_politica` calcula o conjunto de acessos ou prepara a revogação. `operar_em_paralelo` aciona um ramo `operar_sistema` por sistema. O resultado de cada ramo é aguardado antes da próxima etapa.
- `aguardar_gestor` usa `RequestInput` com o gestor, os recursos pendentes e o schema da decisão. Os acessos comuns já estão presentes quando a API retorna a pendência.
- [api.py](esteira/api.py) usa `App`, `Runner` e `SqliteSessionService`. A rota de resposta associa o `FunctionResponse` ao ID da pausa e à invocação original. O ADK reaproveita os resultados dos nós já concluídos. Os logs de negócio são registrados explicitamente nos pontos de extração, resposta e chamada externa em [registro.py](esteira/registro.py).
- A API é o adaptador HTTP. Os serviços originais da Nimbus são dependências externas consultadas por HTTP e MCP.

## Garantias

| Garantia | Onde é aplicada |
|---|---|
| A política decide os acessos | [politica.py](esteira/politica.py) em `Politica.admissao` combina `todos`, `por_time` e `por_nivel`, elimina repetições e separa os sensíveis. `aplicar_politica` recebe somente o pedido validado. O schema do Gemini não contém acessos. |
| O gestor decide sobre os sensíveis | [workflow.py](esteira/workflow.py) em `processar_pedido` conclui os ramos comuns antes de `aguardar_gestor`. Apenas um `aprovado: true` válido aciona o lote sensível. [api.py](esteira/api.py) persiste o estado e rejeita em `responder` uma pendência que já foi resolvida com 409. |
| Uma escrita bem-sucedida produz um único efeito | [sistemas.py](esteira/sistemas.py) em `Sistemas.criar` trata o 409 do e-mail, usa o PUT do GitHub e mantém uma chave estável no chat. `atribuir_papel` consulta o estado na nuvem antes de gravar e após um 504. Uma falha de transporte ambígua sem confirmação encerra o pedido com erro em vez de repetir às cegas. As retentativas são limitadas e fazem espera progressiva. |
| Os quatro sistemas trabalham em paralelo | [workflow.py](esteira/workflow.py) em `operar_em_paralelo` inicia os filhos independentes do ADK antes de fazer a junção com `asyncio.gather`. O pedido só avança quando todos os ramos terminam. |
| O desligamento revoga todos os acessos | [politica.py](esteira/politica.py) em `Politica.desligamento` reúne times e canais de toda a política. [sistemas.py](esteira/sistemas.py) em `revogar` confere os registros do e-mail alvo e em `revogar_nuvem` remove as atribuições retornadas pela consulta desse e-mail. As remoções aceitam ausências previstas no contrato e são repetidas diante de indisponibilidade transitória. |

[registro.py](esteira/registro.py) armazena a trilha em ordem, incluindo o resultado de cada tentativa HTTP, em um banco separado das sessões do ADK. Os dois bancos persistem na pasta configurada em `NIMBUS_DB_DIR`.

## Como rodar

Use Python 3.12 ou superior, `uv` e uma chave do Google AI Studio. O projeto fixa Google ADK `2.16.1`.

```sh
cp .env.example .env
uv sync
```

Preencha `GOOGLE_API_KEY` em `.env`. `GEMINI_MODEL` seleciona o modelo conforme a cota do seu projeto. As URLs dos serviços são definidas por `NIMBUS_SISTEMAS_URL` e `NIMBUS_DIRETORIO_URL`. `NIMBUS_DB_DIR` indica a pasta persistente, `var` por padrão.

Na raiz do projeto, execute em três terminais:

```sh
uv run nimbus-sistemas
uv run nimbus-diretorio
uv run nimbus-api
```

A documentação interativa da API fica em `http://localhost:8000/docs`. Abra um pedido com `POST /pedidos`. Use `POST /pedidos/{pedido_id}/respostas` para retornar um esclarecimento ou uma decisão com o `pendencia_id` recebido. Consulte `GET /pedidos/{pedido_id}` para o estado e `GET /pedidos/{pedido_id}/trilha` para a auditoria.

```sh
curl -sS http://localhost:8000/pedidos \
  -H 'Content-Type: application/json' \
  -d '{"texto":"Admissão da Carla Mendes, engenheira de software plena no time de Risco."}'
```
