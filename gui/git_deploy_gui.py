#!/usr/bin/env python3
"""Interface gráfica (Tkinter) para o sistema git-deploy.

Gerencia os mesmos perfis usados por bin/profile.sh e bin/deploy.sh
(arquivos em ../profiles/*.conf), então é compatível com o CLI e com o
git-deploy.exe — pode usar qualquer um dos três.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import queue
import time
from datetime import datetime
from pathlib import Path

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog


def _resource_base() -> Path:
    """Base dos recursos somente-leitura (bin/). Congelado (PyInstaller) usa
    sys._MEIPASS / pasta do executável; script normal usa a raiz do projeto."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent.parent


def _data_base() -> Path:
    """Base dos dados graváveis (profiles/). Congelado usa a pasta do
    executável (persiste entre execuções); script normal, a raiz do projeto."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


SCRIPT_DIR = Path(__file__).resolve().parent
BIN_DIR = _resource_base() / "bin"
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


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    kwargs.setdefault("encoding", "utf-8")
    kwargs.setdefault("errors", "replace")
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


def to_bash_path(path: str) -> str:
    """Barras normais para consumo confiável pelo Git Bash (git/tar)."""
    if REMOTE_RE.match(path):
        return path
    return path.replace("\\", "/")


def current_deployer(source_dir: str | None = None) -> str:
    """Quem está disparando o deploy: git config user.name da origem ou usuário do SO."""
    if source_dir:
        name = run(["git", "-C", source_dir, "config", "user.name"]).stdout.strip()
        if name:
            return name
    return os.environ.get("USERNAME") or os.environ.get("USER") or "desconhecido"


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
        self.rollback_mode = d.get("ROLLBACK_MODE", "ask")

    def save(self):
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
            "ROLLBACK_MODE": self.rollback_mode,
        })

    @staticmethod
    def list_all() -> list["Profile"]:
        return sorted(
            (Profile(p) for p in PROFILES_DIR.glob("*.conf")),
            key=lambda p: p.name.lower(),
        )


def is_git_repo(path: str) -> bool:
    """Aceita tanto um repositório normal (com subpasta .git) quanto um
    repositório bare (que é o próprio git-dir: contém HEAD, objects e refs)."""
    if not path:
        return False
    p = Path(path)
    if (p / ".git").exists():
        return True
    return (p / "HEAD").exists() and (p / "objects").is_dir() and (p / "refs").is_dir()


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
             f"mkdir -p '{path}/backups' '{path}/hooks' '{profile.work_tree}'"])
        run(["scp", "-q", str(hook_post_receive), f"{host}:{path}/hooks/post-receive"])
        run(["scp", "-q", str(hook_rollback), f"{host}:{path}/hooks/rollback.sh"])
        run(["ssh", host, f"chmod +x '{path}/hooks/post-receive' '{path}/hooks/rollback.sh'"])

        conf_content = "\n".join([
            f'WORK_TREE="{to_bash_path(profile.work_tree)}"',
            f'BRANCH="{profile.branch}"',
            f'KEEP="{profile.keep}"',
            f'BUILD_CMD="{getattr(profile, "build_cmd", "")}"',
            f'DEPLOY_CMD="{profile.deploy_cmd}"',
            f'PUBLISH_DIR="{getattr(profile, "publish_dir", "")}"',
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
            "BUILD_CMD": getattr(profile, "build_cmd", ""),
            "DEPLOY_CMD": profile.deploy_cmd,
            "PUBLISH_DIR": getattr(profile, "publish_dir", ""),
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
        work_tree.mkdir(parents=True, exist_ok=True)

        if any(work_tree.iterdir()):
            safety_ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            safety_file = bare / "backups" / f"pre-rollback-{safety_ts}.tar.gz"
            log(f"Criando backup de segurança do estado atual: {safety_file.name}")
            with tarfile.open(safety_file, "w:gz") as tf:
                for item in work_tree.iterdir():
                    tf.add(item, arcname=item.name)

        log(f"Removendo conteúdo atual de {work_tree} ...")
        for item in work_tree.iterdir():
            if item.is_dir():
                shutil.rmtree(item)
            else:
                item.unlink()

        log(f"Extraindo {backup_file.name} em {work_tree} ...")
        with tarfile.open(backup_file, "r:gz") as tf:
            tf.extractall(work_tree)
        log("Rollback concluído.")


class DeployWorker(threading.Thread):
    """Roda 'git push' num repo local em background e envia eventos pra GUI via queue."""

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
            self.emit("log", f"Enviando para '{remote_name}' ({self.profile.bare_repo}) como '{deployer}'...\n")

            proc = subprocess.Popen(
                ["git", "-C", self.source_dir, "push",
                 "-o", f"deployer={deployer}", remote_name,
                 f"HEAD:refs/heads/{self.profile.branch}"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, encoding="utf-8", errors="replace",
            )
            progress_re = re.compile(r"\[PROGRESS (\d+)%\]")
            for line in proc.stdout:
                self.emit("log", line)
                m = progress_re.search(line)
                if m:
                    self.emit("progress", int(m.group(1)))
            proc.wait()

            self.emit("log", "\nVerificando resultado do deploy...\n")
            status = read_status_file(self.profile)
            self.emit("done", status)
        except Exception as ex:  # noqa: BLE001
            self.emit("error", str(ex))


class ProfileDialog(tk.Toplevel):
    def __init__(self, master, profile: Profile | None = None, on_saved=None):
        super().__init__(master)
        self.on_saved = on_saved
        self.editing = profile is not None
        self.profile = profile or Profile(PROFILES_DIR / "novo.conf")
        self.title("Editar perfil" if self.editing else "Novo perfil de deploy")
        self.resizable(False, False)
        self.grab_set()

        pad = {"padx": 8, "pady": 4}
        row = 0

        tk.Label(self, text="Nome do perfil:").grid(row=row, column=0, sticky="e", **pad)
        self.name_var = tk.StringVar(value=self.profile.name if self.editing else "")
        name_entry = tk.Entry(self, textvariable=self.name_var, width=40)
        name_entry.grid(row=row, column=1, columnspan=2, sticky="w", **pad)
        if self.editing:
            name_entry.config(state="disabled")
        row += 1

        tk.Label(self, text="Repositório bare\n(local ou user@host:/caminho):", justify="left").grid(
            row=row, column=0, sticky="e", **pad)
        self.bare_var = tk.StringVar(value=self.profile.bare_repo)
        tk.Entry(self, textvariable=self.bare_var, width=40).grid(row=row, column=1, sticky="w", **pad)
        tk.Button(self, text="Procurar...", command=self._browse_bare).grid(row=row, column=2, **pad)
        row += 1

        tk.Label(self, text="Diretório de deploy\n(work-tree):", justify="left").grid(
            row=row, column=0, sticky="e", **pad)
        self.work_var = tk.StringVar(value=self.profile.work_tree)
        tk.Entry(self, textvariable=self.work_var, width=40).grid(row=row, column=1, sticky="w", **pad)
        tk.Button(self, text="Procurar...", command=self._browse_work).grid(row=row, column=2, **pad)
        row += 1

        tk.Label(self, text="Branch monitorada:").grid(row=row, column=0, sticky="e", **pad)
        self.branch_var = tk.StringVar(value=self.profile.branch or "main")
        tk.Entry(self, textvariable=self.branch_var, width=40).grid(row=row, column=1, columnspan=2, sticky="w", **pad)
        row += 1

        tk.Label(self, text="Backups a manter:").grid(row=row, column=0, sticky="e", **pad)
        self.keep_var = tk.StringVar(value=self.profile.keep or "10")
        tk.Entry(self, textvariable=self.keep_var, width=10).grid(row=row, column=1, sticky="w", **pad)
        row += 1

        tk.Label(self, text="Comando de build/restart\n(opcional):", justify="left").grid(
            row=row, column=0, sticky="e", **pad)
        self.cmd_var = tk.StringVar(value=self.profile.deploy_cmd)
        tk.Entry(self, textvariable=self.cmd_var, width=40).grid(row=row, column=1, columnspan=2, sticky="w", **pad)
        row += 1

        tk.Label(self, text="Rollback em caso de falha:").grid(row=row, column=0, sticky="e", **pad)
        self.rb_var = tk.StringVar(value=self.profile.rollback_mode or "ask")
        rb_frame = tk.Frame(self)
        rb_frame.grid(row=row, column=1, columnspan=2, sticky="w", **pad)
        tk.Radiobutton(rb_frame, text="Automático", variable=self.rb_var, value="auto").pack(anchor="w")
        tk.Radiobutton(rb_frame, text="Perguntar antes (recomendado)", variable=self.rb_var, value="ask").pack(anchor="w")
        tk.Radiobutton(rb_frame, text="Manual (nunca sozinho)", variable=self.rb_var, value="manual").pack(anchor="w")
        row += 1

        btn_frame = tk.Frame(self)
        btn_frame.grid(row=row, column=0, columnspan=3, pady=10)
        tk.Button(btn_frame, text="Salvar", width=12, command=self._save).pack(side="left", padx=4)
        tk.Button(btn_frame, text="Cancelar", width=12, command=self.destroy).pack(side="left", padx=4)

    def _browse_bare(self):
        d = filedialog.askdirectory(title="Escolha (ou crie) a pasta do repositório bare")
        if d:
            self.bare_var.set(d)

    def _browse_work(self):
        d = filedialog.askdirectory(title="Escolha a pasta de deploy (work-tree)")
        if d:
            self.work_var.set(d)

    def _save(self):
        name = self.name_var.get().strip()
        if not name:
            messagebox.showerror("Erro", "Informe o nome do perfil.", parent=self)
            return
        target_path = PROFILES_DIR / f"{name}.conf"
        if not self.editing and target_path.exists():
            messagebox.showerror("Erro", f"Já existe um perfil chamado '{name}'.", parent=self)
            return

        self.profile.path = target_path
        self.profile.name = name
        self.profile.bare_repo = self.bare_var.get().strip()
        self.profile.work_tree = self.work_var.get().strip()
        self.profile.branch = self.branch_var.get().strip() or "main"
        self.profile.keep = self.keep_var.get().strip() or "10"
        self.profile.deploy_cmd = self.cmd_var.get().strip()
        self.profile.rollback_mode = self.rb_var.get()

        if not self.profile.bare_repo or not self.profile.work_tree:
            messagebox.showerror("Erro", "Preencha o repositório bare e o diretório de deploy.", parent=self)
            return

        def worker():
            try:
                setup_bare_repo(self.profile, log=lambda m: None)
                self.profile.save()
                self.after(0, self._on_success)
            except Exception as ex:  # noqa: BLE001
                self.after(0, lambda: messagebox.showerror("Erro ao configurar", str(ex), parent=self))

        threading.Thread(target=worker, daemon=True).start()

    def after(self, ms, func):
        self.master.after(ms, func)

    def _on_success(self):
        messagebox.showinfo("Sucesso", f"Perfil '{self.profile.name}' salvo.", parent=self)
        if self.on_saved:
            self.on_saved()
        self.destroy()


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("git-deploy — GUI")
        self.geometry("880x600")
        self.source_dir = tk.StringVar(value=os.getcwd())
        self.current_profile: Profile | None = None

        self._build_layout()
        self._refresh_profiles()

    def _build_layout(self):
        main = tk.Frame(self)
        main.pack(fill="both", expand=True, padx=10, pady=10)

        left = tk.Frame(main, width=220)
        left.pack(side="left", fill="y", padx=(0, 10))

        tk.Label(left, text="Perfis de deploy", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        self.profile_list = tk.Listbox(left, height=15, exportselection=False)
        self.profile_list.pack(fill="y", expand=True, pady=4)
        self.profile_list.bind("<<ListboxSelect>>", self._on_select_profile)

        btns = tk.Frame(left)
        btns.pack(fill="x", pady=4)
        tk.Button(btns, text="Novo", command=self._new_profile).pack(side="left", expand=True, fill="x")
        tk.Button(btns, text="Editar", command=self._edit_profile).pack(side="left", expand=True, fill="x")
        tk.Button(btns, text="Excluir", command=self._delete_profile).pack(side="left", expand=True, fill="x")

        right = tk.Frame(main)
        right.pack(side="left", fill="both", expand=True)

        info = tk.LabelFrame(right, text="Perfil selecionado")
        info.pack(fill="x", pady=(0, 8))
        self.info_label = tk.Label(info, text="Nenhum perfil selecionado.", justify="left", anchor="w")
        self.info_label.pack(fill="x", padx=6, pady=6)

        deploy_frame = tk.LabelFrame(right, text="Deploy")
        deploy_frame.pack(fill="x", pady=(0, 8))

        src_row = tk.Frame(deploy_frame)
        src_row.pack(fill="x", padx=6, pady=4)
        tk.Label(src_row, text="Repositório de origem:").pack(side="left")
        tk.Entry(src_row, textvariable=self.source_dir, width=50).pack(side="left", padx=6, fill="x", expand=True)
        tk.Button(src_row, text="Procurar...", command=self._browse_source).pack(side="left")

        action_row = tk.Frame(deploy_frame)
        action_row.pack(fill="x", padx=6, pady=4)
        self.deploy_btn = tk.Button(action_row, text="Fazer deploy", command=self._start_deploy)
        self.deploy_btn.pack(side="left")
        self.rollback_btn = tk.Button(action_row, text="Rollback...", command=self._open_rollback)
        self.rollback_btn.pack(side="left", padx=6)

        self.progress = ttk.Progressbar(deploy_frame, orient="horizontal", mode="determinate", maximum=100)
        self.progress.pack(fill="x", padx=6, pady=(4, 8))

        log_frame = tk.LabelFrame(right, text="Log")
        log_frame.pack(fill="both", expand=True)
        self.log_text = tk.Text(log_frame, height=18, state="disabled", bg="#111", fg="#ddd")
        self.log_text.pack(fill="both", expand=True, padx=4, pady=4)

    # ---------- perfis ----------

    def _refresh_profiles(self):
        self.profile_list.delete(0, "end")
        for p in Profile.list_all():
            self.profile_list.insert("end", p.name)
        self.current_profile = None
        self.info_label.config(text="Nenhum perfil selecionado.")

    def _on_select_profile(self, _evt=None):
        sel = self.profile_list.curselection()
        if not sel:
            return
        name = self.profile_list.get(sel[0])
        self.current_profile = Profile(PROFILES_DIR / f"{name}.conf")
        p = self.current_profile
        self.info_label.config(text=(
            f"Nome: {p.name}\n"
            f"Repositório bare: {p.bare_repo}\n"
            f"Diretório de deploy: {p.work_tree}\n"
            f"Branch: {p.branch}   |   Backups mantidos: {p.keep}   |   Rollback: {p.rollback_mode}\n"
            f"Comando: {p.deploy_cmd or '(nenhum)'}"
        ))

    def _new_profile(self):
        ProfileDialog(self, on_saved=self._refresh_profiles)

    def _edit_profile(self):
        if not self.current_profile:
            messagebox.showwarning("Aviso", "Selecione um perfil primeiro.")
            return
        ProfileDialog(self, profile=self.current_profile, on_saved=self._refresh_profiles)

    def _delete_profile(self):
        if not self.current_profile:
            messagebox.showwarning("Aviso", "Selecione um perfil primeiro.")
            return
        p = self.current_profile
        if not messagebox.askyesno("Confirmar", f"Excluir o perfil '{p.name}'?"):
            return
        wipe = messagebox.askyesno(
            "Repositório",
            f"Também apagar o repositório bare e os backups em:\n{p.bare_repo}\n\n"
            "Isso é irreversível.",
        )
        if wipe:
            try:
                if is_remote(p.bare_repo):
                    run(["ssh", remote_host(p.bare_repo), f"rm -rf '{remote_path(p.bare_repo)}'"])
                else:
                    shutil.rmtree(p.bare_repo, ignore_errors=True)
            except Exception as ex:  # noqa: BLE001
                messagebox.showerror("Erro", f"Falha ao apagar repositório: {ex}")
        p.path.unlink(missing_ok=True)
        self._refresh_profiles()

    # ---------- deploy ----------

    def _browse_source(self):
        d = filedialog.askdirectory(title="Escolha o repositório git a publicar")
        if d:
            self.source_dir.set(d)

    def _append_log(self, text: str):
        self.log_text.config(state="normal")
        self.log_text.insert("end", text)
        self.log_text.see("end")
        self.log_text.config(state="disabled")

    def _start_deploy(self):
        if not self.current_profile:
            messagebox.showwarning("Aviso", "Selecione um perfil primeiro.")
            return
        src = self.source_dir.get().strip()
        if not src or not is_git_repo(src):
            messagebox.showerror("Erro", "Escolha uma pasta que seja um repositório git válido.")
            return

        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.config(state="disabled")
        self.progress["value"] = 0
        self.deploy_btn.config(state="disabled")

        q: "queue.Queue" = queue.Queue()
        worker = DeployWorker(src, self.current_profile, q)
        worker.start()
        self.after(100, self._poll_deploy_queue, q, self.current_profile)

    def _poll_deploy_queue(self, q: "queue.Queue", profile: Profile):
        try:
            while True:
                kind, payload = q.get_nowait()
                if kind == "log":
                    self._append_log(payload)
                elif kind == "progress":
                    self.progress["value"] = payload
                elif kind == "error":
                    self._append_log(f"\nERRO: {payload}\n")
                    self.deploy_btn.config(state="normal")
                    messagebox.showerror("Erro no deploy", payload)
                    return
                elif kind == "done":
                    self._on_deploy_done(profile, payload)
                    return
        except queue.Empty:
            pass
        self.after(100, self._poll_deploy_queue, q, profile)

    def _on_deploy_done(self, profile: Profile, status: dict):
        self.deploy_btn.config(state="normal")
        self.progress["value"] = 100 if status.get("STATUS") == "ok" else self.progress["value"]

        if status.get("STATUS") == "ok":
            self._append_log("\n✔ Deploy concluído com sucesso.\n")
            messagebox.showinfo("Sucesso", f"Deploy do perfil '{profile.name}' concluído com sucesso.")
            return

        self._append_log("\n✘ Deploy FALHOU.\n")
        auto_rolled = status.get("AUTO_ROLLED_BACK") == "yes"
        backup = status.get("BACKUP", "")

        if auto_rolled:
            self._append_log("O sistema já restaurou automaticamente o backup anterior (modo: auto).\n")
            messagebox.showwarning("Deploy falhou", "O deploy falhou, mas o backup anterior já foi restaurado automaticamente.")
            return

        if not backup:
            self._append_log("Não havia backup anterior disponível para restaurar.\n")
            messagebox.showwarning("Deploy falhou", "O deploy falhou e não havia backup anterior para restaurar.")
            return

        backup_name = Path(backup).name
        mode = status.get("ROLLBACK_MODE", profile.rollback_mode)

        if mode == "ask":
            if messagebox.askyesno(
                "Deploy falhou",
                f"O deploy do perfil '{profile.name}' falhou.\n\n"
                f"Backup disponível: {backup_name}\n\n"
                "Deseja reverter para esse backup agora?",
            ):
                self._run_rollback(profile, backup_name)
            else:
                self._append_log("Usuário optou por não reverter agora.\n")
        else:
            self._append_log(f"Modo de rollback é 'manual'. Backup disponível: {backup_name}\n")
            messagebox.showwarning(
                "Deploy falhou",
                f"O deploy falhou. Modo de rollback é manual.\n"
                f"Use o botão 'Rollback...' para restaurar '{backup_name}' quando quiser.",
            )

    # ---------- rollback ----------

    def _run_rollback(self, profile: Profile, backup_name: str):
        def worker():
            try:
                do_rollback(profile, backup_name, log=lambda m: self.q_log(m))
                self.after(0, lambda: messagebox.showinfo("Rollback", "Rollback concluído com sucesso."))
            except Exception as ex:  # noqa: BLE001
                self.after(0, lambda: messagebox.showerror("Erro no rollback", str(ex)))

        threading.Thread(target=worker, daemon=True).start()

    def q_log(self, msg: str):
        self.after(0, lambda: self._append_log(msg + "\n"))

    def _open_rollback(self):
        if not self.current_profile:
            messagebox.showwarning("Aviso", "Selecione um perfil primeiro.")
            return
        profile = self.current_profile

        try:
            backups = list_backups(profile)
        except Exception as ex:  # noqa: BLE001
            messagebox.showerror("Erro", f"Não foi possível listar backups: {ex}")
            return

        if not backups:
            messagebox.showinfo("Rollback", "Nenhum backup disponível para esse perfil.")
            return

        win = tk.Toplevel(self)
        win.title(f"Rollback — {profile.name}")
        win.geometry("420x360")
        win.grab_set()

        tk.Label(win, text="Escolha o backup para restaurar\n(mais recente primeiro):", justify="left").pack(
            anchor="w", padx=8, pady=6)
        lb = tk.Listbox(win, width=50, height=14)
        for b in backups:
            lb.insert("end", b)
        lb.pack(fill="both", expand=True, padx=8, pady=4)
        lb.select_set(0)

        def confirm():
            sel = lb.curselection()
            if not sel:
                return
            backup_name = lb.get(sel[0])
            if not messagebox.askyesno(
                "Confirmar rollback",
                f"Restaurar '{backup_name}'?\n\nIsso sobrescreve o diretório de deploy atual\n"
                f"({profile.work_tree}).",
                parent=win,
            ):
                return
            win.destroy()
            self._run_rollback(profile, backup_name)

        btn_row = tk.Frame(win)
        btn_row.pack(fill="x", pady=8)
        tk.Button(btn_row, text="Restaurar", command=confirm).pack(side="left", padx=8)
        tk.Button(btn_row, text="Cancelar", command=win.destroy).pack(side="left")


def main():
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
