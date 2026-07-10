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
import tarfile
import threading
import queue
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
BIN_DIR = SCRIPT_DIR.parent / "bin"
PROFILES_DIR = SCRIPT_DIR.parent / "profiles"
TEMPLATES_DIR = SCRIPT_DIR.parent / "templates"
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


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    # encoding/errors garantem que saídas UTF-8 (acentos vindos dos hooks) não
    # quebrem no console cp1252 padrão do Windows.
    kwargs.setdefault("encoding", "utf-8")
    kwargs.setdefault("errors", "replace")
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
        self.bare_repo = d.get("BARE_REPO", "")
        self.work_tree = d.get("WORK_TREE", "")
        self.branch = d.get("BRANCH", "main")
        self.keep = d.get("KEEP", "10")
        self.build_cmd = d.get("BUILD_CMD", "")
        self.deploy_cmd = d.get("DEPLOY_CMD", "")
        self.publish_dir = d.get("PUBLISH_DIR", "")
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
            "BARE_REPO": self.bare_repo,
            "WORK_TREE": self.work_tree,
            "BRANCH": self.branch,
            "KEEP": self.keep,
            "BUILD_CMD": self.build_cmd,
            "DEPLOY_CMD": self.deploy_cmd,
            "PUBLISH_DIR": self.publish_dir,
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
        run(["ssh", host, f"chmod +x '{path}/hooks/post-receive' '{path}/hooks/rollback.sh'"])

        conf_content = "\n".join([
            f'WORK_TREE="{to_bash_path(profile.work_tree)}"',
            f'BRANCH="{profile.branch}"',
            f'KEEP="{profile.keep}"',
            f'BUILD_CMD="{profile.build_cmd}"',
            f'DEPLOY_CMD="{profile.deploy_cmd}"',
            f'PUBLISH_DIR="{profile.publish_dir}"',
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
        os.chmod(hooks_dir / "post-receive", 0o755)
        os.chmod(hooks_dir / "rollback.sh", 0o755)

        write_conf(bare / "deploy.conf", {
            "WORK_TREE": to_bash_path(profile.work_tree),
            "BRANCH": profile.branch,
            "KEEP": profile.keep,
            "BUILD_CMD": profile.build_cmd,
            "DEPLOY_CMD": profile.deploy_cmd,
            "PUBLISH_DIR": profile.publish_dir,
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


def backup_info(profile: Profile) -> list[dict]:
    """Retorna [{name, size, mtime}] para exibir backups de forma amigável (só local)."""
    result = []
    if is_remote(profile.bare_repo):
        for name in list_backups(profile):
            result.append({"name": name, "size": "?", "mtime": ""})
        return result
    backups_dir = Path(profile.bare_repo) / "backups"
    if not backups_dir.exists():
        return result
    for f in sorted(backups_dir.glob("backup-*.tar.gz"),
                    key=lambda x: x.stat().st_mtime, reverse=True):
        st = f.stat()
        result.append({
            "name": f.name,
            "size": _human_size(st.st_size),
            "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%d/%m/%Y %H:%M"),
        })
    return result


def _human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def do_rollback(profile: Profile, backup_name: str, log=lambda *_: None) -> None:
    if is_remote(profile.bare_repo):
        host = remote_host(profile.bare_repo)
        path = remote_path(profile.bare_repo)
        log(f"Restaurando '{backup_name}' no servidor remoto...")
        p = run(["ssh", host, f"'{path}/hooks/rollback.sh' '{backup_name}' -y"])
        log(p.stdout)
        if p.returncode != 0:
            raise RuntimeError(p.stderr or "rollback remoto falhou")
    else:
        bare = Path(profile.bare_repo)
        backup_file = bare / "backups" / backup_name
        if not backup_file.exists():
            raise RuntimeError(f"Backup não encontrado: {backup_file}")
        work_tree = Path(profile.work_tree)
        work_tree.parent.mkdir(parents=True, exist_ok=True)

        # backup de segurança do estado atual (para desfazer o rollback)
        if work_tree.exists() and any(work_tree.iterdir()):
            safety_ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            safety_file = bare / "backups" / f"pre-rollback-{safety_ts}.tar.gz"
            log(f"Criando backup de segurança do estado atual: {safety_file.name}")
            with tarfile.open(safety_file, "w:gz") as tf:
                for item in work_tree.iterdir():
                    tf.add(item, arcname=item.name)

        # ROLLBACK ATÔMICO: extrai para um diretório novo e só então faz o swap.
        # Se a extração falhar no meio, a produção atual continua intacta.
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        staging = work_tree.parent / f"{work_tree.name}.rollback.{ts}.{os.getpid()}"
        old_dir = work_tree.parent / f"{work_tree.name}.old.{ts}.{os.getpid()}"
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True)
        try:
            log(f"Extraindo {backup_file.name} em área isolada ...")
            with tarfile.open(backup_file, "r:gz") as tf:
                tf.extractall(staging)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

        log("Trocando (swap) para o release restaurado ...")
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
        log("Rollback concluído.")


def is_git_repo(path: str) -> bool:
    return bool(path) and (Path(path) / ".git").exists()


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
