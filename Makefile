.DEFAULT_GOAL := help

ifeq ($(OS),Windows_NT)
PYTHON ?= python
else
PYTHON ?= python3
endif

.PHONY: help env up fund run down stop reset purge pull status

env: ## Cria .venv, instala dependências e configura .env.
	@"$(PYTHON)" scripts/project.py env

up: ## Inicia a chain e o IPFS local. Baixa as imagens se estiverem ausentes.
	@"$(PYTHON)" scripts/project.py up

fund: ## Financia as quatro contas. Repetir transfere o saldo novamente.
	@"$(PYTHON)" scripts/project.py fund

run: ## Executa a interface em primeiro plano; encerre com Ctrl+C. Opcionalmente use PORT=<NUM_PORTA> para subir em uma porta diferente.
	@"$(PYTHON)" scripts/project.py run $(if $(PORT),--port "$(PORT)",)

stop: ## Apenas para os containers; mantém containers, volumes e imagem.
	@"$(PYTHON)" scripts/project.py stop

down: ## Remove containers e redes; mantém volumes, imagem e arquivos locais.
	@"$(PYTHON)" scripts/project.py down

pull: ## Baixa as imagens da chain e do IPFS, sem iniciar os containers.
	@"$(PYTHON)" scripts/project.py pull

status: ## Mostra o estado dos containers, incluindo os parados.
	@"$(PYTHON)" scripts/project.py status

reset: ## Remove containers, volumes e dados locais de execução. Depende de confirmação.
	@"$(PYTHON)" scripts/project.py reset

purge: ## Igual ao reset, mas remove também as imagens da chain e do IPFS. Depende de confirmação.
	@"$(PYTHON)" scripts/project.py purge

help: ## Mostra este descritor de comandos.
	@"$(PYTHON)" scripts/project.py help
