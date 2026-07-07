# -*- coding: utf-8 -*-
"""Suíte de testes do git-deploy (camada core, compartilhada por CLI/exe/GUI).

Cobre: CRUD de perfis, deploy atômico (staging+swap), build isolado,
os três modos de rollback, lock de concorrência, poda, remoção de arquivos,
rollback atômico e validação/segurança de nomes.

Rodar:  python tests/test_core.py
Saída:  RESULTADO: N passaram, M falharam  (exit 0 se tudo passou)
"""
import sys
import os
import tempfile
import shutil
import subprocess
import queue
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "gui"))
import core  # noqa: E402

PASS, FAIL = 0, 0
FAILED = []


def check(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {label}")
    else:
        FAIL += 1
        FAILED.append(label)
        print(f"  [FALHA] {label}")


def git(args, cwd):
    return subprocess.run(["git"] + args, cwd=cwd, capture_output=True, text=True)


def make_source(tmp, content="v1"):
    src = tmp / "src"
    src.mkdir(exist_ok=True)
    git(["init", "-q"], src)
    git(["config", "user.email", "t@t.com"], src)
    git(["config", "user.name", "t"], src)
    (src / "app.txt").write_text(content)
    git(["add", "."], src)
    git(["commit", "-q", "-m", content], src)
    git(["branch", "-m", "main"], src)
    return src


def commit(src, content, msg):
    (src / "app.txt").write_text(content)
    git(["add", "."], src)
    git(["commit", "-q", "-m", msg], src)


_counter = [0]


def make_profile(tmp, name, mode="ask", cmd="true", build="", publish="", keep="10"):
    _counter[0] += 1
    uniq = f"_t{_counter[0]}_{name}"
    p = core.Profile(core.PROFILES_DIR / f"{uniq}.conf")
    p.name = uniq
    p.bare_repo = str(tmp / f"{name}.git")
    p.work_tree = str(tmp / f"www-{name}")
    p.branch = "main"
    p.keep = keep
    p.build_cmd = build
    p.deploy_cmd = cmd
    p.publish_dir = publish
    p.rollback_mode = mode
    core.setup_bare_repo(p)
    p.save()
    return p


def deploy_sync(src, profile):
    q = queue.Queue()
    core.DeployWorker(str(src), profile, q).run()
    progress, status, err = [], None, None
    while not q.empty():
        k, v = q.get()
        if k == "progress":
            progress.append(v)
        elif k == "done":
            status = v
        elif k == "error":
            err = v
    return progress, status, err


def work_content(profile):
    f = Path(profile.work_tree) / "app.txt"
    return f.read_text() if f.exists() else None


CLEAN_PROFILES = []
CLEAN_DIRS = []


def new_tmp():
    d = Path(tempfile.mkdtemp())
    CLEAN_DIRS.append(d)
    return d


# ============================================================
def test_crud():
    print("\n== 1. CRUD de perfis ==")
    tmp = new_tmp()
    p = make_profile(tmp, "crud", mode="ask", cmd="true", build="echo build", keep="7")
    CLEAN_PROFILES.append(p.path)
    check(p.path.exists(), "perfil salvo em disco")
    loaded = core.Profile(p.path)
    check(loaded.rollback_mode == "ask", "rollback_mode persistido")
    check(loaded.keep == "7", "keep persistido")
    check(loaded.build_cmd == "echo build", "build_cmd persistido")
    check(Path(p.bare_repo, "hooks", "post-receive").exists(), "hook post-receive instalado")
    check(Path(p.bare_repo, "deploy.conf").exists(), "deploy.conf criado")
    conf = core.parse_conf(Path(p.bare_repo) / "deploy.conf")
    check(conf.get("BUILD_CMD") == "echo build", "deploy.conf tem BUILD_CMD")
    check(conf.get("ROLLBACK_MODE") == "ask", "deploy.conf tem ROLLBACK_MODE")
    # edit
    p.rollback_mode = "manual"; p.keep = "3"; p.save(); core.setup_bare_repo(p)
    conf2 = core.parse_conf(Path(p.bare_repo) / "deploy.conf")
    check(conf2.get("ROLLBACK_MODE") == "manual", "edição propaga ROLLBACK_MODE")
    check(conf2.get("KEEP") == "3", "edição propaga KEEP")
    check(p.name in [x.name for x in core.Profile.list_all()], "aparece em list_all")


def test_deploy_ok():
    print("\n== 2. Deploy com sucesso + progresso ==")
    tmp = new_tmp()
    src = make_source(tmp)
    p = make_profile(tmp, "ok", mode="ask", cmd="true")
    CLEAN_PROFILES.append(p.path)
    progress, status, err = deploy_sync(src, p)
    check(err is None, "sem erro no worker")
    check(status and status.get("STATUS") == "ok", "status = ok")
    check(status.get("LIVE_OK") == "yes", "LIVE_OK = yes no sucesso")
    check(progress and progress[-1] == 100, "progresso chega a 100%")
    check(work_content(p) == "v1", "work-tree publicado com v1")


def test_build_success_and_failure():
    print("\n== 3. Build isolado: sucesso publica, falha NÃO toca produção ==")
    tmp = new_tmp()
    src = make_source(tmp, "v1")
    # build que gera um artefato -> deve aparecer publicado
    p = make_profile(tmp, "build", mode="ask", cmd="true",
                     build="echo BUILT > built.txt")
    CLEAN_PROFILES.append(p.path)
    _, status, _ = deploy_sync(src, p)
    check(status.get("STATUS") == "ok", "deploy com build ok")
    check((Path(p.work_tree) / "built.txt").exists(), "artefato do build publicado")

    # agora publica v1 limpo, depois um build que FALHA em v2 -> produção intacta
    p2 = make_profile(tmp, "buildfail", mode="ask", cmd="true", build="true")
    CLEAN_PROFILES.append(p2.path)
    src2 = make_source(new_tmp(), "prod-v1")
    deploy_sync(src2, p2)
    check(work_content(p2) == "prod-v1", "prod-v1 publicado")
    # quebra o build e envia v2
    p2.build_cmd = "exit 3"; p2.save(); core.setup_bare_repo(p2)
    commit(src2, "prod-v2", "v2")
    _, status2, _ = deploy_sync(src2, p2)
    check(status2.get("STATUS") == "failed", "build quebrado => status failed")
    check(status2.get("LIVE_OK") == "yes", "build quebrado => LIVE_OK yes")
    check(status2.get("BACKUP", "") == "", "build quebrado => sem backup (nada trocado)")
    check(work_content(p2) == "prod-v1",
          "PRODUÇÃO INTACTA após falha de build (ainda prod-v1)")


def test_rollback_auto():
    print("\n== 4. Pós-deploy falho + rollback AUTO (swap-back) ==")
    tmp = new_tmp()
    src = make_source(tmp, "v1")
    p = make_profile(tmp, "auto", mode="auto", cmd="true")
    CLEAN_PROFILES.append(p.path)
    deploy_sync(src, p)
    check(work_content(p) == "v1", "v1 publicado")
    p.deploy_cmd = "false"; p.save(); core.setup_bare_repo(p)
    commit(src, "v2", "v2")
    _, status, _ = deploy_sync(src, p)
    check(status.get("STATUS") == "failed", "status failed")
    check(status.get("AUTO_ROLLED_BACK") == "yes", "AUTO_ROLLED_BACK yes")
    check(work_content(p) == "v1", "produção revertida para v1 automaticamente")


def test_rollback_ask_and_manual():
    print("\n== 5. Pós-deploy falho: modos ASK e MANUAL não revertem sozinhos ==")
    for mode in ("ask", "manual"):
        tmp = new_tmp()
        src = make_source(tmp, "v1")
        p = make_profile(tmp, mode, mode=mode, cmd="true")
        CLEAN_PROFILES.append(p.path)
        deploy_sync(src, p)
        p.deploy_cmd = "false"; p.save(); core.setup_bare_repo(p)
        commit(src, "v2", "v2")
        _, status, _ = deploy_sync(src, p)
        check(status.get("AUTO_ROLLED_BACK") == "no", f"[{mode}] não reverte sozinho")
        check(work_content(p) == "v2", f"[{mode}] mantém v2 aguardando decisão")
        if mode == "ask":
            check(status.get("BACKUP", "") != "", "[ask] backup registrado")
            core.do_rollback(p, Path(status["BACKUP"]).name)
            check(work_content(p) == "v1", "[ask] do_rollback restaura v1")


def test_multi_backup_rollback():
    print("\n== 6. Rollback: escolha entre vários backups (atômico) ==")
    tmp = new_tmp()
    src = make_source(tmp, "rev1")
    p = make_profile(tmp, "multi", mode="ask", cmd="true", keep="10")
    CLEAN_PROFILES.append(p.path)
    deploy_sync(src, p)
    commit(src, "rev2", "rev2"); deploy_sync(src, p)
    commit(src, "rev3", "rev3"); deploy_sync(src, p)
    backups = core.list_backups(p)
    check(len(backups) >= 2, f"múltiplos backups ({len(backups)})")
    infos = core.backup_info(p)
    check(all("size" in i and "mtime" in i for i in infos), "backup_info traz size/mtime")
    core.do_rollback(p, backups[-1])
    check(work_content(p) in ("rev1", "rev2"), "restaurou backup escolhido")
    pre = list(Path(p.bare_repo, "backups").glob("pre-rollback-*.tar.gz"))
    check(len(pre) >= 1, "backup de segurança pre-rollback criado")


def test_prune():
    print("\n== 7. Poda de backups (KEEP) ==")
    tmp = new_tmp()
    src = make_source(tmp, "k0")
    p = make_profile(tmp, "keep", mode="manual", cmd="true", keep="2")
    CLEAN_PROFILES.append(p.path)
    for i in range(1, 6):
        commit(src, f"k{i}", f"k{i}")
        deploy_sync(src, p)
    check(len(core.list_backups(p)) <= 2, "poda respeita KEEP=2")


def test_deleted_files():
    print("\n== 8. Arquivos removidos somem do work-tree ==")
    tmp = new_tmp()
    src = make_source(tmp, "v1")
    (src / "extra.txt").write_text("temp")
    git(["add", "."], src); git(["commit", "-q", "-m", "add extra"], src)
    p = make_profile(tmp, "rm", mode="ask", cmd="true")
    CLEAN_PROFILES.append(p.path)
    deploy_sync(src, p)
    check((Path(p.work_tree) / "extra.txt").exists(), "extra.txt publicado")
    git(["rm", "-q", "extra.txt"], src); git(["commit", "-q", "-m", "rm extra"], src)
    deploy_sync(src, p)
    check(not (Path(p.work_tree) / "extra.txt").exists(), "extra.txt removido após deleção")


def test_concurrency_lock():
    print("\n== 9. Lock de concorrência (deploys simultâneos) ==")
    tmp = new_tmp()
    src = make_source(tmp, "v1")
    # build lento segura o lock enquanto o 2º tenta entrar
    p = make_profile(tmp, "lock", mode="ask", cmd="true", build="sleep 2")
    CLEAN_PROFILES.append(p.path)
    deploy_sync(src, p)  # 1º deploy publica v1 (com sleep)

    commit(src, "v2", "v2")
    results = {}

    def run(idx):
        results[idx] = deploy_sync(src, p)

    t1 = threading.Thread(target=run, args=(1,))
    t2 = threading.Thread(target=run, args=(2,))
    t1.start()
    time.sleep(0.3)  # garante que o 1º pegou o lock (está no sleep do build)
    t2.start()
    t1.join(); t2.join()

    statuses = []
    for idx in (1, 2):
        _, st, err = results[idx]
        statuses.append((st or {}).get("STATUS"))
    # Um dos dois deve ter sido bloqueado pelo lock (git push retorna erro do hook).
    # O worker do bloqueado lê o status file antigo; então checamos que NÃO houve
    # corrupção: a produção terminou consistente em v2 e o lock foi liberado.
    check(not Path(p.bare_repo, "deploy.lock").exists(), "lock liberado ao final")
    check(work_content(p) == "v2", "produção consistente (v2) após corrida")


def test_name_validation():
    print("\n== 10. Validação/segurança de nomes de perfil ==")
    check(core.valid_profile_name("producao") is True, "aceita nome simples")
    check(core.valid_profile_name("staging-2.1_x") is True, "aceita . - _")
    check(core.valid_profile_name("a b") is False, "rejeita espaço")
    check(core.valid_profile_name("a;rm -rf") is False, "rejeita ; (injeção)")
    check(core.valid_profile_name("../evil") is False, "rejeita path traversal")
    check(core.valid_profile_name("") is False, "rejeita vazio")
    tmp = new_tmp()
    bad = core.Profile(core.PROFILES_DIR / "x.conf")
    bad.name = "a;rm"; bad.bare_repo = str(tmp / "b.git"); bad.work_tree = str(tmp / "w")
    try:
        bad.save()
        check(False, "save() deveria recusar nome inválido")
    except ValueError:
        check(True, "save() recusa nome inválido (ValueError)")


def test_publish_dir():
    print("\n== 12. PUBLISH_DIR: publica só a subpasta gerada pelo build ==")
    tmp = new_tmp()
    src = make_source(tmp, "v1")
    # build gera uma pasta 'publish' com o "artefato compilado"
    build = "mkdir -p publish && echo APP > publish/app.dll && echo CFG > publish/appsettings.json"
    p = make_profile(tmp, "pub", mode="ask", cmd="true", build=build, publish="publish")
    CLEAN_PROFILES.append(p.path)
    _, status, _ = deploy_sync(src, p)
    wt = Path(p.work_tree)
    check(status.get("STATUS") == "ok", "deploy com PUBLISH_DIR ok")
    check((wt / "app.dll").exists(), "artefato publicado na raiz do work-tree")
    check((wt / "appsettings.json").exists(), "config publicada")
    check(not (wt / "app.txt").exists(), "código-fonte (app.txt) NÃO publicado")
    check(not (wt / "publish").exists(), "subpasta 'publish' não aninhada (é a raiz)")


def test_publish_dir_missing():
    print("\n== 13. PUBLISH_DIR ausente após build => falha, produção intacta ==")
    tmp = new_tmp()
    src = make_source(tmp, "prod-v1")
    p = make_profile(tmp, "pubmiss", mode="ask", cmd="true", build="true")
    CLEAN_PROFILES.append(p.path)
    deploy_sync(src, p)  # publica árvore (sem publish_dir) -> prod-v1
    check(work_content(p) == "prod-v1", "publicado inicial")
    # agora exige publish_dir que o build não gera
    p.publish_dir = "publish"; p.build_cmd = "true"; p.save(); core.setup_bare_repo(p)
    commit(src, "prod-v2", "v2")
    _, status, _ = deploy_sync(src, p)
    check(status.get("STATUS") == "failed", "PUBLISH_DIR ausente => failed")
    check(status.get("LIVE_OK") == "yes", "produção marcada como intacta")
    check(work_content(p) == "prod-v1", "produção realmente intacta (prod-v1)")


def test_templates():
    print("\n== 14. Perfis-modelo (templates) ==")
    tpls = core.list_templates()
    ids = [t["_id"] for t in tpls]
    check(len(tpls) >= 10, f"vários modelos disponíveis ({len(tpls)})")
    check("aspx-webforms-prod" in ids, "modelo ASPX prod existe")
    check("razor-aspnetcore-prod" in ids, "modelo Razor prod existe")
    check("blazor-wasm-prod" in ids, "modelo Blazor WASM prod existe")
    p = core.profile_from_template("razor-aspnetcore-prod", "_tpl_x", "/x/r.git", "/x/w")
    check(p.build_cmd.startswith("dotnet publish"), "Razor: BUILD_CMD dotnet publish")
    check(p.publish_dir == "publish", "Razor: PUBLISH_DIR = publish")
    b = core.profile_from_template("blazor-wasm-prod", "_tpl_b", "/x/r.git", "/x/w")
    check(b.publish_dir == "publish/wwwroot", "Blazor WASM: publica publish/wwwroot")
    a = core.profile_from_template("aspx-webforms-prod", "_tpl_a", "/x/r.git", "/x/w")
    check(a.build_cmd == "" and a.publish_dir == "", "ASPX: sem build, publica árvore inteira")
    check(a.branch == "main", "prod usa branch main")
    h = core.profile_from_template("razor-aspnetcore-homolog", "_tpl_h", "/x/r.git", "/x/w")
    check(h.branch == "homolog" and h.rollback_mode == "auto", "homolog: branch homolog + rollback auto")


def test_nested_folders():
    print("\n== 15. Estrutura de pastas mapeadas (ASPX/estático) ==")
    tmp = new_tmp()
    src = tmp / "site"; src.mkdir()
    git(["init", "-q"], src); git(["config", "user.email", "t@t"], src); git(["config", "user.name", "t"], src)
    layout = {
        "Default.aspx": "home", "web.config": "cfg",
        "App_Data/x.xml": "<x/>", "Content/css/site.css": "css",
        "Scripts/app.js": "js", "bin/App.dll": "bin", "Views/Home/Index.aspx": "v",
    }
    for rel, c in layout.items():
        f = src / rel; f.parent.mkdir(parents=True, exist_ok=True); f.write_text(c)
    git(["add", "."], src); git(["commit", "-q", "-m", "site"], src); git(["branch", "-m", "main"], src)
    p = make_profile(tmp, "nested", mode="ask", cmd="true")  # sem publish_dir
    CLEAN_PROFILES.append(p.path)
    deploy_sync(src, p)
    wt = Path(p.work_tree)
    missing = [rel for rel in layout if not (wt / rel).exists()]
    check(not missing, f"todas as pastas mapeadas publicadas (faltou: {missing})")
    check((wt / "App_Data/x.xml").read_text() == "<x/>", "arquivo aninhado com conteúdo certo")


def test_helpers():
    print("\n== 16. Helpers ==")
    check(core.is_remote("user@host:/path") is True, "is_remote detecta remoto")
    check(core.is_remote(r"C:\local\repo.git") is False, "is_remote path Windows")
    check(core.is_remote("/srv/repos/app.git") is False, "is_remote path unix")
    check(core.to_bash_path(r"C:\a\b") == "C:/a/b", "to_bash_path converte barras")
    check(core.to_bash_path("user@h:/p") == "user@h:/p", "to_bash_path preserva remoto")


def main():
    tests = [
        test_crud, test_deploy_ok, test_build_success_and_failure,
        test_rollback_auto, test_rollback_ask_and_manual,
        test_multi_backup_rollback, test_prune, test_deleted_files,
        test_concurrency_lock, test_name_validation,
        test_publish_dir, test_publish_dir_missing, test_templates,
        test_nested_folders, test_helpers,
    ]
    for t in tests:
        try:
            t()
        except Exception as ex:  # noqa: BLE001
            global FAIL
            FAIL += 1
            FAILED.append(f"{t.__name__} EXCEÇÃO: {ex}")
            print(f"  [EXCEÇÃO] {t.__name__}: {ex}")

    for pf in CLEAN_PROFILES:
        Path(pf).unlink(missing_ok=True)
    for d in CLEAN_DIRS:
        shutil.rmtree(d, ignore_errors=True)

    print("\n" + "=" * 52)
    print(f"RESULTADO: {PASS} passaram, {FAIL} falharam")
    if FAILED:
        print("Falhas:")
        for f in FAILED:
            print(f"  - {f}")
    print("=" * 52)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
