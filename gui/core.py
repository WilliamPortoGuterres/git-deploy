#!/usr/bin/env python3
"""Lógica de backend do git-deploy (sem UI).

Compartilhado pela GUI moderna (app.py) e pela GUI clássica (git_deploy_gui.py).
Trabalha com os mesmos perfis em ../profiles/*.conf usados pelo CLI e pelo .exe.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import queue
from datetime import datetime
from pathlib import Path


def _resource_base() -> Path:
    """Base dos recursos SOMENTE-LEITURA embutidos (bin/, templates/).

    - Congelado com PyInstaller (onefile): sys._MEIPASS (pasta temporária de
      extração onde os --add-data foram colocados).
    - Congelado onedir: pasta do próprio executável.
    - Script normal (python app.py): a raiz do projeto (pai de gui/).
    """
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent.parent


def _data_base() -> Path:
    """Base dos dados GRAVÁVEIS/persistentes (profiles/).

    Nunca fica dentro do .exe: no modo congelado usamos a pasta do executável,
    para os perfis sobreviverem entre execuções e continuarem compatíveis com o
    CLI/.exe. No modo script, a raiz do projeto (mesmo lugar de sempre).
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


SCRIPT_DIR = Path(__file__).resolve().parent
BIN_DIR = _resource_base() / "bin"
TEMPLATES_DIR = _resource_base() / "templates"
PROFILES_DIR = _data_base() / "profiles"
PROFILES_DIR.mkdir(parents=True, exist_ok=True)

REMOTE_RE = re.compile(r"^[^@\s]+@[^:\s]+:.+$")


def is_remote(addr: str) -> bool:
    return bool(REMOTE_RE.match(addr))


def remote_host(addr: str) -> str:
    return addr.split(":", 1)[0]


def remote_path(addr: str) -> str:
    return addr.split(":", 1)[1]


def parse_conf(path: Path) -> dict:
    data = {}
    if not path.exists():
        return data
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        m = re.match(r'^([A-Z_]+)="?(.*?)"?$', line)
        if m:
            data[m.group(1)] = m.group(2)
    return data


def write_conf(path: Path, data: dict) -> None:
    lines = [f'{k}="{v}"' for k, v in data.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# No Windows, quando a GUI é empacotada com PyInstaller em modo "janela" (sem
# console), subprocessos herdam handles de stdio inválidos e podem TRAVAR, além
# de piscar janelas de console. CREATE_NO_WINDOW + stdin=DEVNULL evita ambos.
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _win_no_window(kwargs: dict) -> None:
    kwargs.setdefault("stdin", subprocess.DEVNULL)
    if os.name == "nt":
        kwargs.setdefault("creationflags", CREATE_NO_WINDOW)


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    # encoding/errors garantem que saídas UTF-8 (acentos vindos dos hooks) não
    # quebrem no console cp1252 padrão do Windows.
    kwargs.setdefault("encoding", "utf-8")
    kwargs.setdefault("errors", "replace")
    _win_no_window(kwargs)
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


def to_bash_path(path: str) -> str:
    """Converte um caminho para forma com barras normais, que o Git Bash
    (git e tar) consome de forma confiável. Ex: C:\\Users\\x -> C:/Users/x.

    Caminhos remotos (user@host:/...) e caminhos unix são devolvidos como estão.
    Essencial porque as barras invertidas do Windows são destruídas quando o
    bash faz 'source' do deploy.conf.
    """
    if is_remote(path):
        return path
    return path.replace("\\", "/")


NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def valid_profile_name(name: str) -> bool:
    """Nome só com caracteres seguros — evita injeção quando o nome é usado
    em caminhos, nomes de remote git e comandos ssh."""
    return bool(name) and bool(NAME_RE.match(name)) and name not in (".", "..")


class Profile:
    def __init__(self, path: Path):
        self.path = path
        self.name = path.stem
        d = parse_conf(path)
        self.software = d.get("SOFTWARE", "")   # agrupamento (aba) na GUI
        self.bare_repo = d.get("BARE_REPO", "")
        self.work_tree = d.get("WORK_TREE", "")
        self.branch = d.get("BRANCH", "main")
        self.keep = d.get("KEEP", "10")
        self.build_cmd = d.get("BUILD_CMD", "")
        self.deploy_cmd = d.get("DEPLOY_CMD", "")
        self.publish_dir = d.get("PUBLISH_DIR", "")
        self.preserve = d.get("PRESERVE", "")   # pastas/arquivos de runtime a manter
        self.source_dir = d.get("SOURCE_DIR", "")  # origem lembrada pela GUI (não usada pelo hook)
        self.rollback_mode = d.get("ROLLBACK_MODE", "ask")

    def save(self):
        if not valid_profile_name(self.name):
            raise ValueError(
                f"Nome de perfil inválido: '{self.name}'. "
                "Use apenas letras, números, ponto, hífen e sublinhado.")
        # normaliza para barras normais: seguro para o bash (deploy.sh/.exe) e
        # aceito por git/pathlib no Windows.
        self.bare_repo = to_bash_path(self.bare_repo)
        self.work_tree = to_bash_path(self.work_tree)
        write_conf(self.path, {
            "NAME": self.name,
            "SOFTWARE": self.software,
            "BARE_REPO": self.bare_repo,
            "WORK_TREE": self.work_tree,
            "BRANCH": self.branch,
            "KEEP": self.keep,
            "BUILD_CMD": self.build_cmd,
            "DEPLOY_CMD": self.deploy_cmd,
            "PUBLISH_DIR": self.publish_dir,
            "PRESERVE": self.preserve,
            "SOURCE_DIR": self.source_dir,
            "ROLLBACK_MODE": self.rollback_mode,
        })

    @staticmethod
    def list_all() -> list["Profile"]:
        return sorted(
            (Profile(p) for p in PROFILES_DIR.glob("*.conf")),
            key=lambda p: p.name.lower(),
        )


# ---------------------------------------------------------------- templates
def list_templates() -> list[dict]:
    """Perfis-modelo prontos (stack × ambiente) em ../templates/*.template."""
    out = []
    if not TEMPLATES_DIR.exists():
        return out
    for f in sorted(TEMPLATES_DIR.glob("*.template")):
        d = parse_conf(f)
        d["_id"] = f.stem
        out.append(d)
    return out


def profile_from_template(template_id: str, profile_name: str,
                          bare_repo: str, work_tree: str) -> "Profile":
    """Cria (em memória) um Profile a partir de um modelo, preenchendo os
    caminhos informados pelo usuário. Não salva — o chamador chama .save()."""
    f = TEMPLATES_DIR / f"{template_id}.template"
    if not f.exists():
        raise FileNotFoundError(f"Modelo '{template_id}' não encontrado.")
    d = parse_conf(f)
    p = Profile(PROFILES_DIR / f"{profile_name}.conf")
    p.name = profile_name
    p.bare_repo = bare_repo
    p.work_tree = work_tree
    p.branch = d.get("BRANCH", "main")
    p.keep = d.get("KEEP", "10")
    p.build_cmd = d.get("BUILD_CMD", "")
    p.deploy_cmd = d.get("DEPLOY_CMD", "")
    p.publish_dir = d.get("PUBLISH_DIR", "")
    p.rollback_mode = d.get("ROLLBACK_MODE", "ask")
    return p


def setup_bare_repo(profile: Profile, log=lambda *_: None) -> None:
    """Cria/atualiza o repositório bare e instala os hooks (local ou via SSH)."""
    hook_post_receive = BIN_DIR / "post-receive"
    hook_rollback = BIN_DIR / "rollback.sh"
    hook_deploy_now = BIN_DIR / "deploy-now.sh"
    hook_deploy_incr = BIN_DIR / "deploy-incremental.sh"

    if is_remote(profile.bare_repo):
        host = remote_host(profile.bare_repo)
        path = remote_path(profile.bare_repo)
        log(f"Configurando repositório remoto em {host}:{path} ...")
        run(["ssh", host,
             f"mkdir -p '{path}' && (git init --bare '{path}' 2>/dev/null || true) && "
             f"git --git-dir='{path}' config receive.advertisePushOptions true && "
             f"mkdir -p '{path}/backups' '{path}/hooks' '{profile.work_tree}'"])
        run(["scp", "-q", str(hook_post_receive), f"{host}:{path}/hooks/post-receive"])
        run(["scp", "-q", str(hook_rollback), f"{host}:{path}/hooks/rollback.sh"])
        run(["scp", "-q", str(hook_deploy_now), f"{host}:{path}/hooks/deploy-now.sh"])
        run(["scp", "-q", str(hook_deploy_incr), f"{host}:{path}/hooks/deploy-incremental.sh"])
        run(["ssh", host, f"chmod +x '{path}/hooks/post-receive' '{path}/hooks/rollback.sh' '{path}/hooks/deploy-now.sh' '{path}/hooks/deploy-incremental.sh'"])

        conf_content = "\n".join([
            f'NAME="{profile.name}"',
            f'WORK_TREE="{to_bash_path(profile.work_tree)}"',
            f'BRANCH="{profile.branch}"',
            f'KEEP="{profile.keep}"',
            f'BUILD_CMD="{profile.build_cmd}"',
            f'DEPLOY_CMD="{profile.deploy_cmd}"',
            f'PUBLISH_DIR="{profile.publish_dir}"',
            f'PRESERVE="{profile.preserve}"',
            f'ROLLBACK_MODE="{profile.rollback_mode}"',
            "",
        ])
        p = subprocess.run(["ssh", host, f"cat > '{path}/deploy.conf'"],
                            input=conf_content, text=True, capture_output=True)
        if p.returncode != 0:
            raise RuntimeError(f"Falha ao gravar deploy.conf remoto: {p.stderr}")
    else:
        bare = Path(profile.bare_repo)
        log(f"Configurando repositório local em {bare} ...")
        bare.mkdir(parents=True, exist_ok=True)
        if not (bare / "refs").exists():
            r = run(["git", "init", "--bare", str(bare)])
            if r.returncode != 0:
                raise RuntimeError(f"git init --bare falhou: {r.stderr}")
        # habilita push options para o hook receber o deployer (git push -o deployer=...)
        run(["git", "--git-dir", str(bare), "config", "receive.advertisePushOptions", "true"])
        (bare / "backups").mkdir(exist_ok=True)
        Path(profile.work_tree).mkdir(parents=True, exist_ok=True)
        hooks_dir = bare / "hooks"
        hooks_dir.mkdir(exist_ok=True)
        shutil.copy2(hook_post_receive, hooks_dir / "post-receive")
        shutil.copy2(hook_rollback, hooks_dir / "rollback.sh")
        shutil.copy2(hook_deploy_now, hooks_dir / "deploy-now.sh")
        shutil.copy2(hook_deploy_incr, hooks_dir / "deploy-incremental.sh")
        os.chmod(hooks_dir / "post-receive", 0o755)
        os.chmod(hooks_dir / "rollback.sh", 0o755)
        os.chmod(hooks_dir / "deploy-now.sh", 0o755)
        os.chmod(hooks_dir / "deploy-incremental.sh", 0o755)

        write_conf(bare / "deploy.conf", {
            "NAME": profile.name,
            "WORK_TREE": to_bash_path(profile.work_tree),
            "BRANCH": profile.branch,
            "KEEP": profile.keep,
            "BUILD_CMD": profile.build_cmd,
            "DEPLOY_CMD": profile.deploy_cmd,
            "PUBLISH_DIR": profile.publish_dir,
            "PRESERVE": profile.preserve,
            "ROLLBACK_MODE": profile.rollback_mode,
        })
    log("Configuração concluída.")


def read_status_file(profile: Profile) -> dict:
    if is_remote(profile.bare_repo):
        host = remote_host(profile.bare_repo)
        path = remote_path(profile.bare_repo)
        p = run(["ssh", host, f"cat '{path}/last_deploy.status' 2>/dev/null"])
        raw = p.stdout
    else:
        f = Path(profile.bare_repo) / "last_deploy.status"
        raw = f.read_text(encoding="utf-8") if f.exists() else ""
    data = {}
    for line in raw.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip()
    return data


def list_backups(profile: Profile) -> list[str]:
    if is_remote(profile.bare_repo):
        host = remote_host(profile.bare_repo)
        path = remote_path(profile.bare_repo)
        p = run(["ssh", host, f"ls -1t '{path}/backups' 2>/dev/null"])
        names = [l for l in p.stdout.splitlines() if l.startswith("backup-") and l.endswith(".tar.gz")]
    else:
        backups_dir = Path(profile.bare_repo) / "backups"
        if not backups_dir.exists():
            return []
        names = sorted(
            (f.name for f in backups_dir.glob("backup-*.tar.gz")),
            key=lambda n: (backups_dir / n).stat().st_mtime,
            reverse=True,
        )
    return names


def _read_meta(path: Path) -> dict:
    """Lê um arquivo .meta (chave=valor por linha) ao lado de um backup."""
    data = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                data[k.strip()] = v.strip()
    except Exception:  # noqa: BLE001
        pass
    return data


def backup_info(profile: Profile) -> list[dict]:
    """Retorna [{name, size, mtime, branch, label}] para exibir backups de forma
    amigável (só local). Inclui os backups de deploy e os de pré-rollback."""
    result = []
    if is_remote(profile.bare_repo):
        for name in list_backups(profile):
            result.append({"name": name, "size": "?", "mtime": "",
                           "branch": "", "label": ""})
        return result
    backups_dir = Path(profile.bare_repo) / "backups"
    if not backups_dir.exists():
        return result
    files = list(backups_dir.glob("backup-*.tar.gz")) + \
        list(backups_dir.glob("pre-rollback-*.tar.gz"))
    for f in sorted(files, key=lambda x: x.stat().st_mtime, reverse=True):
        st = f.stat()
        meta = _read_meta(f.with_suffix("").with_suffix(".meta"))
        result.append({
            "name": f.name,
            "size": _human_size(st.st_size),
            "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%d/%m/%Y %H:%M"),
            "branch": meta.get("BRANCH", ""),
            "label": meta.get("LABEL", ""),
        })
    return result


def backup_is_incremental(profile: Profile, backup_name: str) -> bool:
    """True se o backup foi criado por um deploy incremental (contém só o delta)."""
    if is_remote(profile.bare_repo):
        return backup_name.startswith("backup-")  # meta remoto não lido aqui; heurística
    meta = _read_meta((Path(profile.bare_repo) / "backups" / backup_name)
                      .with_suffix("").with_suffix(".meta"))
    return meta.get("MODE") == "incremental"


def backup_affected_files(profile: Profile, backup_name: str) -> list[str]:
    """Lista os arquivos que um rollback deste backup afeta: os contidos no .tar.gz
    (versões a repor) mais os registrados em .added (a remover). Só local."""
    if is_remote(profile.bare_repo):
        return []
    bf = Path(profile.bare_repo) / "backups" / backup_name
    names: set[str] = set()
    try:
        with tarfile.open(bf, "r:gz") as tf:
            for n in tf.getnames():
                n = n.lstrip("./").strip()
                if n:
                    names.add(n)
    except Exception:  # noqa: BLE001
        pass
    added = bf.with_suffix("").with_suffix(".added")
    if added.exists():
        for line in added.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                names.add(line)
    return sorted(names)


def _human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def _append_history_line(profile: Profile, kv: str) -> None:
    """Acrescenta uma linha ao deploy-history.log do bare (auditoria)."""
    line = f"{datetime.now().strftime('%Y-%m-%dT%H:%M:%S')} | {kv}\n"
    try:
        if is_remote(profile.bare_repo):
            host = remote_host(profile.bare_repo)
            path = remote_path(profile.bare_repo)
            run(["ssh", host, f"cat >> '{path}/deploy-history.log'"], input=line)
        else:
            with open(Path(profile.bare_repo) / "deploy-history.log", "a",
                      encoding="utf-8") as fh:
                fh.write(line)
    except Exception:  # noqa: BLE001
        pass


def _parse_history_line(line: str) -> dict | None:
    parts = [x.strip() for x in line.split("|")]
    if not parts or not parts[0]:
        return None
    rec = {"dt": parts[0]}
    for kv in parts[1:]:
        if "=" in kv:
            k, v = kv.split("=", 1)
            rec[k.strip().lower()] = v.strip()
    return rec


def _read_history_lines(profile: Profile) -> list[str]:
    if is_remote(profile.bare_repo):
        host = remote_host(profile.bare_repo)
        path = remote_path(profile.bare_repo)
        r = run(["ssh", host, f"cat '{path}/deploy-history.log' 2>/dev/null"])
        return r.stdout.splitlines()
    f = Path(profile.bare_repo) / "deploy-history.log"
    if f.exists():
        return f.read_text(encoding="utf-8", errors="replace").splitlines()
    return []


def read_audit(profiles: "list[Profile] | None" = None) -> list[dict]:
    """Consolida o histórico de deploys/rollbacks de todos os perfis (projetos),
    para a tela de auditoria. Cada registro traz projeto, perfil, ação, autor etc."""
    if profiles is None:
        profiles = Profile.list_all()
    out: list[dict] = []
    for p in profiles:
        for ln in _read_history_lines(p):
            if not ln.strip():
                continue
            rec = _parse_history_line(ln)
            if not rec:
                continue
            rec.setdefault("action", "deploy")
            rec.setdefault("mode", "completo")
            rec["project"] = (getattr(p, "software", "") or "").strip() or "Geral"
            rec["profile"] = p.name
            rec["target"] = p.work_tree
            rec["bare"] = p.bare_repo
            out.append(rec)
    out.sort(key=lambda r: r.get("dt", ""), reverse=True)
    return out


def do_rollback(profile: Profile, backup_name: str, log=lambda *_: None,
                progress=lambda *_: None) -> None:
    progress(0)
    if is_remote(profile.bare_repo):
        host = remote_host(profile.bare_repo)
        path = remote_path(profile.bare_repo)
        log(f"Restaurando '{backup_name}' no servidor remoto...")
        progress(30)
        p = run(["ssh", host, f"'{path}/hooks/rollback.sh' '{backup_name}' -y"])
        log(p.stdout)
        if p.returncode != 0:
            raise RuntimeError(p.stderr or "rollback remoto falhou")
        progress(100)
        _append_history_line(profile,
                             f"ACTION=rollback | STATUS=ok | restored={backup_name} | "
                             f"deployer={current_deployer(None)}")
    else:
        bare = Path(profile.bare_repo)
        backup_file = bare / "backups" / backup_name
        if not backup_file.exists():
            raise RuntimeError(f"Backup não encontrado: {backup_file}")
        work_tree = Path(profile.work_tree)
        work_tree.parent.mkdir(parents=True, exist_ok=True)

        bmeta = _read_meta(backup_file.with_suffix("").with_suffix(".meta"))
        is_incr = bmeta.get("MODE") == "incremental"

        # backup de segurança do estado atual (para desfazer o rollback).
        # Incremental -> PARCIAL: só os arquivos que o rollback vai mexer.
        if work_tree.exists() and any(work_tree.iterdir()):
            safety_ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            safety_file = bare / "backups" / f"pre-rollback-{safety_ts}.tar.gz"
            safety_meta = safety_file.with_suffix("").with_suffix(".meta")
            if is_incr:
                affected = backup_affected_files(profile, backup_name)
                existing = [f for f in affected if (work_tree / f).exists()]
                missing = [f for f in affected if not (work_tree / f).exists()]
                log(f"Backup de segurança PARCIAL ({len(affected)} arquivo(s) afetados): "
                    f"{safety_file.name}")
                progress(20)
                with tarfile.open(safety_file, "w:gz") as tf:
                    for f in existing:
                        tf.add(work_tree / f, arcname=f)
                # os que hoje não existem (serão recriados pelo rollback) -> desfazer = remover
                safety_file.with_suffix("").with_suffix(".added").write_text(
                    "\n".join(missing) + ("\n" if missing else ""), encoding="utf-8")
                safety_meta.write_text(
                    f"PROFILE={profile.name}\n"
                    f"BRANCH={profile.branch}\n"
                    f"CREATED={datetime.now().strftime('%Y-%m-%dT%H:%M:%S')}\n"
                    f"MODE=incremental\n"
                    f"CHANGED={len(affected)}\n"
                    f"LABEL=parcial: {len(affected)} arquivo(s) antes de restaurar '{backup_name}'\n",
                    encoding="utf-8")
            else:
                log(f"Criando backup de segurança do estado atual: {safety_file.name}")
                progress(20)
                with tarfile.open(safety_file, "w:gz") as tf:
                    for item in work_tree.iterdir():
                        tf.add(item, arcname=item.name)
                safety_meta.write_text(
                    f"PROFILE={profile.name}\n"
                    f"BRANCH={profile.branch}\n"
                    f"CREATED={datetime.now().strftime('%Y-%m-%dT%H:%M:%S')}\n"
                    f"LABEL=estado antes de restaurar '{backup_name}'\n",
                    encoding="utf-8")

        # O backup incremental contém SÓ o delta -> restaura por MESCLAGEM (repõe
        # esses arquivos no lugar e remove os que aquele deploy tinha adicionado),
        # sem trocar a árvore inteira. Backup completo -> swap atômico da árvore.
        if is_incr:
            log(f"Backup incremental: restaurando {backup_file.name} por mesclagem ...")
            progress(50)
            with tarfile.open(backup_file, "r:gz") as tf:
                tf.extractall(work_tree)   # repõe as versões anteriores no lugar
            progress(80)
            added_file = backup_file.with_suffix("").with_suffix(".added")
            if added_file.exists():
                removed = 0
                for rel in added_file.read_text(encoding="utf-8").splitlines():
                    rel = rel.strip()
                    if not rel:
                        continue
                    target = work_tree / rel
                    if target.exists():
                        if target.is_dir():
                            shutil.rmtree(target, ignore_errors=True)
                        else:
                            target.unlink()
                        removed += 1
                if removed:
                    log(f"Removidos {removed} arquivo(s) que aquele deploy havia adicionado.")
        else:
            # ROLLBACK ATÔMICO (backup completo): extrai numa pasta nova e faz o swap.
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            staging = work_tree.parent / f"{work_tree.name}.rollback.{ts}.{os.getpid()}"
            old_dir = work_tree.parent / f"{work_tree.name}.old.{ts}.{os.getpid()}"
            if staging.exists():
                shutil.rmtree(staging)
            staging.mkdir(parents=True)
            try:
                log(f"Extraindo {backup_file.name} em área isolada ...")
                progress(50)
                with tarfile.open(backup_file, "r:gz") as tf:
                    tf.extractall(staging)
            except Exception:
                shutil.rmtree(staging, ignore_errors=True)
                raise

            log("Trocando (swap) para o release restaurado ...")
            progress(80)
            if work_tree.exists():
                os.replace(work_tree, old_dir)
            try:
                os.replace(staging, work_tree)
            except Exception:
                if old_dir.exists() and not work_tree.exists():
                    os.replace(old_dir, work_tree)  # desfaz
                shutil.rmtree(staging, ignore_errors=True)
                raise
            shutil.rmtree(old_dir, ignore_errors=True)
        progress(100)
        log("Rollback concluído.")
        _append_history_line(profile,
                             f"ACTION=rollback | STATUS=ok | restored={backup_name} | "
                             f"mode={'incremental' if is_incr else 'completo'} | "
                             f"deployer={current_deployer(None)}")


def is_git_repo(path: str) -> bool:
    """Aceita tanto um repositório normal (com subpasta .git) quanto um
    repositório bare (que é o próprio git-dir: contém HEAD, objects e refs)."""
    if not path:
        return False
    p = Path(path)
    if (p / ".git").exists():
        return True
    # repositório bare
    return (p / "HEAD").exists() and (p / "objects").is_dir() and (p / "refs").is_dir()


def current_deployer(source_dir: str | None = None) -> str:
    """Identidade de quem está disparando o deploy: preferimos o git config
    user.name do repositório de origem; se não houver, caímos no usuário do SO."""
    if source_dir:
        r = run(["git", "-C", source_dir, "config", "user.name"])
        name = r.stdout.strip()
        if name:
            return name
    return os.environ.get("USERNAME") or os.environ.get("USER") or "desconhecido"


class DeployWorker(threading.Thread):
    """Roda 'git push' em background e envia eventos pra GUI via queue."""

    def __init__(self, source_dir: str, profile: Profile, out_queue: "queue.Queue"):
        super().__init__(daemon=True)
        self.source_dir = source_dir
        self.profile = profile
        self.q = out_queue

    def emit(self, kind: str, payload):
        self.q.put((kind, payload))

    def run(self):
        try:
            remote_name = f"deploy-{self.profile.name}"
            r = run(["git", "-C", self.source_dir, "remote"])
            existing = r.stdout.split()
            if remote_name in existing:
                run(["git", "-C", self.source_dir, "remote", "set-url", remote_name, self.profile.bare_repo])
            else:
                run(["git", "-C", self.source_dir, "remote", "add", remote_name, self.profile.bare_repo])

            deployer = current_deployer(self.source_dir)
            self.emit("log", f"Enviando para '{remote_name}' ({self.profile.bare_repo}) como '{deployer}'...")

            proc = subprocess.Popen(
                ["git", "-C", self.source_dir, "push",
                 "-o", f"deployer={deployer}", remote_name,
                 f"HEAD:refs/heads/{self.profile.branch}"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
                text=True, bufsize=1, encoding="utf-8", errors="replace",
            )
            progress_re = re.compile(r"\[PROGRESS (\d+)%\]")
            clean_re = re.compile(r"^\s*remote:\s?|\s+$")
            for line in proc.stdout:
                stripped = line.rstrip("\n")
                m = progress_re.search(stripped)
                if m:
                    self.emit("progress", int(m.group(1)))
                    # extrai a mensagem depois do [PROGRESS x%]
                    msg = stripped.split("]", 1)[-1].strip()
                    self.emit("log", msg)
                else:
                    txt = re.sub(r"^\s*remote:\s?", "", stripped).rstrip()
                    if txt:
                        self.emit("log", txt)
            proc.wait()

            self.emit("log", "Verificando resultado do deploy...")
            status = read_status_file(self.profile)
            self.emit("done", status)
        except Exception as ex:  # noqa: BLE001
            self.emit("error", str(ex))


def find_bash() -> str:
    """Localiza o bash do Git for Windows. Evita o System32\\bash.exe (WSL), que
    não entende caminhos no formato C:/... . Em Linux/macOS retorna o bash do PATH."""
    if os.name != "nt":
        return shutil.which("bash") or "bash"
    candidates = [
        "C:/Program Files/Git/bin/bash.exe",
        "C:/Program Files/Git/usr/bin/bash.exe",
        "C:/Program Files (x86)/Git/bin/bash.exe",
    ]
    git = shutil.which("git")
    if git:
        gp = Path(git.replace("\\", "/"))
        for anc in gp.parents:
            if anc.name.lower() == "git":
                candidates.insert(0, str(anc / "bin" / "bash.exe"))
                break
    for c in candidates:
        if Path(c).exists():
            return c
    w = shutil.which("bash")
    if w and "system32" not in w.lower():
        return w
    return "bash"


def list_bare_branches(profile: Profile) -> list[str]:
    """Lista as branches existentes no repositório bare (local ou remoto)."""
    fmt = "%(refname:short)"
    if is_remote(profile.bare_repo):
        host = remote_host(profile.bare_repo)
        path = remote_path(profile.bare_repo)
        r = run(["ssh", host,
                 f"git --git-dir='{path}' for-each-ref --format='{fmt}' refs/heads"])
    else:
        r = run(["git", "--git-dir", profile.bare_repo,
                 "for-each-ref", f"--format={fmt}", "refs/heads"])
    branches = [b.strip() for b in r.stdout.splitlines() if b.strip()]
    return branches


class DeployNowWorker(threading.Thread):
    """Dispara o deploy de uma branch LENDO DIRETO do bare (sem push nem cópia
    de trabalho), rodando <bare>/hooks/deploy-now.sh — local ou via SSH."""

    def __init__(self, profile: Profile, branch: str, out_queue: "queue.Queue",
                 incremental: bool = False):
        super().__init__(daemon=True)
        self.profile = profile
        self.branch = branch
        self.q = out_queue
        self.incremental = incremental

    def emit(self, kind: str, payload):
        self.q.put((kind, payload))

    def run(self):
        try:
            deployer = current_deployer(None)
            script_name = "deploy-incremental.sh" if self.incremental else "deploy-now.sh"
            modo = "incremental (só alterados)" if self.incremental else "completo"
            self.emit("log",
                      f"Publicando branch '{self.branch}' ({modo}) direto do bare "
                      f"({self.profile.bare_repo}) como '{deployer}'...")

            if is_remote(self.profile.bare_repo):
                host = remote_host(self.profile.bare_repo)
                path = remote_path(self.profile.bare_repo)
                cmd = ["ssh", host,
                       f"bash '{path}/hooks/{script_name}' '{self.branch}' '{deployer}'"]
            else:
                # bash (Git for Windows) precisa de barras normais no caminho.
                script = to_bash_path(self.profile.bare_repo).rstrip("/") + f"/hooks/{script_name}"
                cmd = [find_bash(), script, self.branch, deployer]

            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
                text=True, bufsize=1, encoding="utf-8", errors="replace",
            )
            progress_re = re.compile(r"\[PROGRESS (\d+)%\]")
            for line in proc.stdout:
                stripped = line.rstrip("\n")
                m = progress_re.search(stripped)
                if m:
                    self.emit("progress", int(m.group(1)))
                    msg = stripped.split("]", 2)[-1].strip()
                    self.emit("log", msg or stripped)
                else:
                    txt = re.sub(r"^\s*remote:\s?", "", stripped).rstrip()
                    if txt:
                        self.emit("log", txt)
            proc.wait()

            self.emit("log", "Verificando resultado do deploy...")
            status = read_status_file(self.profile)
            self.emit("done", status)
        except Exception as ex:  # noqa: BLE001
            self.emit("error", str(ex))
