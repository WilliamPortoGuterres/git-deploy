# git-deploy

Sistema de deploy via `git push` para repositórios `--bare`, com:

- **Deploy atômico (staging + swap)**: cada release é montado numa área isolada
  e só entra em produção via troca quase instantânea. **Se o build falhar, a
  produção não é tocada** — nada quebra no ar.
- **Build isolado + pós-deploy**: `BUILD_CMD` roda no staging (compilar/instalar)
  antes de publicar; `DEPLOY_CMD` roda já publicado (restart/migração).
- **Backup automático** antes de cada troca, com **poda** dos mais antigos.
- **Rollback configurável**: automático (desfaz o swap), com confirmação, ou
  manual — e sempre **atômico** (extrai em área isolada e só então troca).
- **Lock de concorrência**: dois deploys simultâneos não se atropelam.
- **Progresso em %** em tempo real durante o deploy.
- **Auditoria de autoria**: cada deploy registra **quem escreveu/mergeou** o commit
  publicado e **quem disparou o deploy**, num histórico (`deploy-history.log`).
- **Perfis de deploy** (`create` / `edit` / `delete` / `list`) para vários
  destinos (produção, staging, etc.), local ou **remoto via SSH**.
- **3 interfaces** sobre o mesmo núcleo: GUI moderna, CLI e `.exe`.
- **Suíte de testes** automatizada em [tests/](tests/) (54 verificações).

## Conceito: perfis

Cada "perfil" representa um destino de deploy: onde fica o repositório bare,
onde os arquivos são publicados (work-tree), qual branch monitorar, os comandos
de build/pós-deploy e o que fazer se falhar. Você pode ter quantos perfis quiser
(`producao`, `staging`, `cliente-x`...).

## Como o deploy atômico funciona

A cada `git push` para a branch monitorada, o hook `post-receive`:

1. **Adquire um lock** (impede deploys concorrentes no mesmo destino).
2. Faz **checkout do novo commit numa área de staging** (irmã do work-tree).
3. Roda o **`BUILD_CMD` no staging**. Se falhar aqui, descarta o release —
   **a produção continua exatamente como estava** (zero-downtime na falha).
4. Faz **backup** (`.tar.gz`) da produção atual.
5. **Swap por rename**: work-tree ← staging (troca quase instantânea).
6. Roda o **`DEPLOY_CMD`** (restart/migração) no novo release. Se falhar:
   - modo `auto`: **desfaz o swap** (volta o release anterior) na hora;
   - modo `ask`/`manual`: mantém o novo, com o backup disponível para reverter.
7. Grava o resultado e **poda** backups além de `KEEP`.

Como o build acontece antes de tocar a produção, um build quebrado nunca derruba
o site — diferente de abordagens que fazem checkout direto por cima do que está
no ar.

## Publicar só a saída do build (`PUBLISH_DIR`)

Por padrão a **árvore inteira** do repositório é publicada (ideal para
**ASP.NET WebForms/.aspx**, sites estáticos ou PHP — deploy "xcopy" direto do
bare a cada push).

Para stacks compiladas (Razor, Blazor, SPAs), defina **`PUBLISH_DIR`** com a
subpasta que o `BUILD_CMD` gera. Aí o hook publica **apenas** essa saída — não o
código-fonte:

| Stack | `BUILD_CMD` | `PUBLISH_DIR` |
|---|---|---|
| ASP.NET WebForms (.aspx) | *(vazio)* | *(vazio — árvore inteira)* |
| ASP.NET Core Razor/MVC | `dotnet publish -c Release -o publish` | `publish` |
| Blazor Server | `dotnet publish -c Release -o publish` | `publish` |
| Blazor WebAssembly | `dotnet publish -c Release -o publish` | `publish/wwwroot` |
| SPA Node (React/Vue) | `npm ci && npm run build` | `dist` |

Assim você aponta o IIS/servidor direto para o diretório de deploy, que conterá
exatamente o site publicado (`.dll`, `wwwroot`, `web.config`…), não o `.csproj`.

## Perfis-modelo prontos (templates)

Há modelos prontos por **stack × ambiente** (prod / homolog / dev) em
[templates/](templates/). Cada ambiente já vem com a branch e o modo de rollback
adequados (prod → `main`/`ask`; homolog e dev → `homolog`/`dev` com rollback
`auto`).

```bash
bin/profile.sh template                          # lista os modelos
bin/profile.sh from-template razor-aspnetcore-prod meusite-prod
```

Na GUI moderna, use o botão **📄 Modelo** ao lado de "Novo perfil": escolha o
modelo, informe os caminhos e edite o que quiser antes de salvar.

Modelos inclusos: `aspx-webforms-{prod,homolog,dev}`,
`razor-aspnetcore-{prod,homolog,dev}`, `blazor-wasm-{prod,homolog,dev}`,
`blazor-server-{prod,homolog}`, `static-site-prod`, `node-spa-prod`.

## Interface gráfica moderna (recomendada)

Interface dark e responsiva feita com **CustomTkinter**, em
[gui/app.py](gui/app.py). Lê e grava os mesmos perfis em `profiles/*.conf`, então
é totalmente compatível com o CLI e o `.exe` — pode misturar o uso dos três.

**Abrir:**

```powershell
gui\git-deploy.bat          # duplo clique — instala a dependência se faltar e abre sem console
# ou
python gui\app.py
```

Requer Python 3.8+ e o pacote `customtkinter` (`pip install -r gui/requirements.txt`;
o `.bat` já instala automaticamente se estiver faltando).

**O que a GUI oferece:**
- **Sidebar** com todos os perfis em cards (mostrando destino, branch e um badge
  colorido do modo de rollback) e botão **+ Novo perfil**.
- Formulário moderno de **criar/editar** perfil, com seletor visual de pastas
  ("…"), escolha do modo de rollback em botão segmentado e dicas contextuais.
- Painel de **Deploy**: escolha a pasta do repositório de origem, clique em
  **Fazer deploy** e acompanhe uma **barra de progresso** com porcentagem e o
  log em tempo real (backup → checkout → build), com um chip de status
  (⏳ em andamento / ✔ sucesso / ✘ falhou).
- Se o deploy falhar em modo `ask`, aparece um **diálogo perguntando se você
  quer reverter** para o backup recém-criado.
- Botão **Rollback**: abre uma lista de backups (com data e tamanho) para você
  **escolher qual restaurar**.
- Funciona com perfis locais e remotos (SSH), igual ao CLI.

### Empacotar a GUI como `.exe` (PyInstaller)

Dá para gerar um executável único da GUI (não precisa de Python instalado na
máquina de destino — só do Git for Windows, como qualquer deploy):

```powershell
.\gui\build-exe.ps1              # gera gui\dist\git-deploy-gui.exe (moderna)
.\gui\build-exe.ps1 -Classic     # gera também a versão clássica
```

O empacotamento **não perde funcionalidade**:
- os hooks (`bin/post-receive`, `bin/rollback.sh`) e os `templates/` ficam
  **embutidos** no `.exe` (somente-leitura, lidos de dentro do binário);
- os **perfis não ficam cravados**: `profiles/` é criado **ao lado do `.exe`**,
  gravável e persistente entre execuções — e compatível com o CLI/`.exe` C#;
- os **logs de deploy** (`deploy.log`, `deploy-history.log`, `last_deploy.status`)
  continuam sendo gravados **no repositório bare** de cada destino, como sempre —
  não dependem de onde o `.exe` está.

Requer, na máquina que **compila**: `pip install pyinstaller customtkinter`.

### Interface clássica (Tkinter puro, sem dependências)

Se preferir não instalar nada, há também uma versão só com a biblioteca padrão
em [gui/git_deploy_gui.py](gui/git_deploy_gui.py) — mesmas funções, visual mais
simples:

```powershell
gui\git-deploy-gui.bat      # ou: python gui\git_deploy_gui.py
```

## Executável Windows (.exe)

Existe um launcher nativo (`bin/git-deploy.exe`) que faz a mesma coisa que os
scripts abaixo, mas como um binário único do Windows — não precisa saber o
caminho dos `.sh`, nem abrir o Git Bash manualmente:

```powershell
bin\git-deploy.exe profile create
bin\git-deploy.exe deploy producao
bin\git-deploy.exe rollback producao
bin\git-deploy.exe --help
```

Ele localiza o Git Bash instalado automaticamente e executa os scripts
correspondentes (`profile.sh` / `deploy.sh`), mantendo os prompts interativos
(criação de perfil, confirmação de rollback, escolha de backup) funcionando
normalmente. Requer o [Git for Windows](https://git-scm.com/download/win)
instalado (é o mesmo Git usado para os repositórios). O `.exe` é
self-contained (não precisa .NET instalado) e deve ficar na mesma pasta
`bin/` dos scripts `.sh`.

Código-fonte do launcher em [launcher/](launcher/) (C#/.NET 8). Para
recompilar após alguma alteração:

```bash
cd launcher
dotnet publish -c Release -r win-x64 --self-contained true -p:PublishSingleFile=true -o ./out
cp out/git-deploy.exe ../bin/git-deploy.exe
```

## Comandos (scripts .sh, usados internamente pelo .exe)

### Criar um perfil

```bash
bin/profile.sh create
```

Pergunta interativamente:
- Nome do perfil
- Endereço do repositório bare — local (`/srv/repos/app.git`) ou remoto via SSH (`usuario@servidor:/srv/repos/app.git`)
- Endereço do diretório de deploy (work-tree)
- Branch monitorada (padrão `main`)
- Quantos backups manter (padrão `10`)
- Comando de build/restart (opcional, ex: `npm ci && npm run build && pm2 restart app`)
- Modo de rollback:
  - `auto` — restaura sozinho se o deploy falhar
  - `ask` — pergunta antes de restaurar (recomendado)
  - `manual` — nunca restaura sozinho, fica esperando você decidir

O script já cria o repositório bare (local ou remoto), instala os hooks e grava a configuração.

### Editar / excluir / listar perfis

```bash
bin/profile.sh list
bin/profile.sh show producao
bin/profile.sh edit producao     # mesmas perguntas do create, Enter mantém o valor atual
bin/profile.sh delete producao   # pergunta se também quer apagar o repositório/backups
```

### Fazer deploy

Dentro do repositório de trabalho que você quer publicar:

```bash
bin/deploy.sh                # mostra menu para escolher o perfil (se houver mais de um)
bin/deploy.sh producao       # deploy direto nesse perfil
```

Durante o push, o progresso aparece em tempo real:

```
remote: [PROGRESS 0%] Deploy iniciado: main (...)
remote: Autor: Fulano <f@x> · merge por: Ciclano · deploy por: willian
remote: [PROGRESS 30%] Backup concluído.
remote: [PROGRESS 45%] Fazendo checkout...
remote: [PROGRESS 60%] Checkout concluído. Limpando arquivos órfãos.
remote: [PROGRESS 75%] Executando comando de deploy...
remote: [PROGRESS 100%] Deploy concluído com sucesso.
```

Se o deploy falhar e o perfil estiver em modo `ask`, o `deploy.sh` pergunta na hora:

```
✘ Deploy FALHOU (perfil: producao).
  Backup disponível: backup-20260630-205536.tar.gz
  Deseja reverter para esse backup agora? (s/N):
```

No modo `auto`, a restauração já acontece sozinha (sem perguntar). No modo
`manual`, nada é restaurado automaticamente — fica registrado o backup
correspondente até você decidir.

## Auditoria: quem mergeou e quem fez o deploy

Cada deploy registra automaticamente **duas identidades**:

- **Autor / dono do merge** — extraído do próprio commit publicado na branch
  monitorada (`AUTHOR`/`AUTHOR_EMAIL` = autor do commit; `MERGED_BY` = quem fez o
  commit/merge de topo). Num *merge commit*, ambos apontam para quem fez o merge.
- **Quem disparou o deploy** (`DEPLOYER`) — a pessoa que apertou "Fazer deploy" na
  GUI ou rodou `deploy.sh`/`.exe`. É enviado no push via `git push -o deployer=…` e,
  se indisponível, cai no `git config user.name` da origem ou no usuário do SO.

Essas informações aparecem em três lugares:

1. **Na hora**, no log do push e no resultado (GUI e CLI):
   ```
   remote: Autor: Fulano <f@x> · merge por: Ciclano · deploy por: willian
   ```
2. Em **`<bare>/last_deploy.status`**, nos campos `AUTHOR`, `AUTHOR_EMAIL`,
   `MERGED_BY`, `DEPLOYER`, `COMMIT`, `COMMIT_SUBJECT`.
3. Em **`<bare>/deploy-history.log`**, uma linha por deploy (sucesso ou falha):
   ```
   2026-07-10T08:07:20 | STATUS=ok | branch=main | commit=ab54e18 | author=Fulano <f@x> | merged_by=Ciclano | deployer=willian | subject=Merge PR #7
   ```

O envio do `deployer` usa *push options* do git, então os repositórios bare passam a
ser criados/atualizados com `receive.advertisePushOptions=true` (feito
automaticamente ao criar ou salvar um perfil). Em bares antigos ainda não
reconfigurados, o deploy continua funcionando e o `DEPLOYER` cai no usuário do SO —
basta salvar o perfil de novo para habilitar o push option.

### Rollback manual (quando quiser)

```bash
bin/deploy.sh rollback                # escolhe o perfil, depois lista os backups
bin/deploy.sh rollback producao       # direto nesse perfil
```

Lista todos os backups (mais recente primeiro) e pede para você escolher qual restaurar:

```
Backups disponíveis (do mais recente para o mais antigo):
  [ 1] backup-20260630-201500.tar.gz  (12M)
  [ 2] backup-20260629-114210.tar.gz  (12M)
  [ 3] backup-20260628-093000.tar.gz  (11M)

Escolha o número do backup a restaurar (ou 'q' para cancelar):
```

Antes de restaurar, é criado um backup de segurança do estado atual
(`pre-rollback-<timestamp>.tar.gz`), então um rollback manual nunca é destrutivo.
Funciona tanto para perfis locais quanto remotos (via `ssh -t`).

## Estrutura

```
git-deploy/
├── bin/
│   ├── profile.sh        # criar / editar / excluir / listar perfis
│   ├── deploy.sh          # fazer deploy ou rollback usando um perfil
│   ├── post-receive        # hook (instalado automaticamente em cada repo bare)
│   ├── rollback.sh          # hook de rollback (instalado automaticamente)
│   └── setup-deploy.sh        # setup standalone sem perfis (uso avançado/legado)
├── profiles/
│   ├── producao.conf
│   └── staging.conf
└── README.md
```

Dentro de cada repositório bare gerenciado:

```
app.git/
├── hooks/
│   ├── post-receive       # roda a cada push: backup -> checkout -> build -> (rollback se configurado)
│   └── rollback.sh         # rollback manual interativo
├── backups/
│   └── backup-*.tar.gz
├── deploy.conf              # WORK_TREE, BRANCH, KEEP, BUILD_CMD, DEPLOY_CMD, PUBLISH_DIR, ROLLBACK_MODE
├── deploy.lock/               # lock temporário durante um deploy (impede concorrência)
├── last_deploy.status         # resultado do último deploy (STATUS, BACKUP, LIVE_OK, AUTHOR, MERGED_BY, DEPLOYER…)
├── deploy-history.log          # uma linha por deploy: data, status, commit, autor, quem mergeou, deployer
└── deploy.log                  # histórico completo (saída detalhada de cada deploy)
```

## Testes

Suíte automatizada com 54 verificações cobrindo CRUD de perfis, deploy atômico,
build isolado, os três modos de rollback, lock de concorrência, poda, remoção de
arquivos, rollback atômico e validação de nomes:

```bash
bash tests/run-tests.sh      # ou: python tests/test_core.py  (Windows: tests\run-tests.bat)
```

Saída esperada: `RESULTADO: 75 passaram, 0 falharam` (código de saída 0).

Há ainda testes de **cenário real .NET** que fazem `dotnet publish` de verdade
(Razor e Blazor) e o deploy xcopy de ASPX, provando os perfis-modelo ponta a
ponta (pulados automaticamente se o SDK .NET não estiver instalado):

```bash
python tests/test_dotnet_scenarios.py
```

## Segurança

- **Nomes de perfil** são validados (`^[A-Za-z0-9._-]+$`) antes de serem usados em
  caminhos, nomes de remote git e comandos SSH — evita injeção via nome.
- **`BUILD_CMD` e `DEPLOY_CMD` são executados como shell** no destino, por design
  (como um `Makefile`). Trate-os como código confiável: só cadastre perfis e
  comandos em que você confia. Não exponha a criação de perfis a terceiros.
- Caminhos são normalizados para barras normais, evitando quebra/escape ao serem
  interpretados pelo bash.

## Requisitos

- **Git** (Git for Windows no Windows — traz o Git Bash que roda os hooks).
- **Deploy remoto**: acesso **SSH por chave** (sem senha interativa) ao host, com
  `git`, `tar` e `bash` disponíveis lá.
- **GUI moderna**: Python 3.8+ e `customtkinter`.
- **`.exe`**: nenhum requisito extra além do Git for Windows.

## Observações

- O deploy usa **swap por rename**, atômico dentro do mesmo sistema de arquivos —
  por isso o staging fica ao lado do work-tree (mesma partição). Em servidores
  Linux com symlink, o mesmo padrão pode ser adaptado para troca de symlink.
- No Windows, se um processo mantém arquivos do work-tree abertos, o rename do
  swap pode falhar — feche processos que travem a pasta publicada.
- O `git push` sempre atualiza a branch no repositório bare; quem decide se os
  **arquivos publicados** avançam ou voltam é o hook. O histórico do bare reflete
  o que foi enviado, mesmo quando o deploy falha e é revertido.
- Funciona em Linux/macOS e Windows via Git Bash.
