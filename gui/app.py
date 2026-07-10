#!/usr/bin/env python3
"""git-deploy — interface gráfica moderna (CustomTkinter).

UI dark, responsiva, com sidebar de perfis, deploy com barra de progresso
em tempo real, console de log e rollback com seleção de backup.

Usa os mesmos perfis (../profiles/*.conf) do CLI e do .exe.
Requer: customtkinter  (pip install customtkinter)
"""
from __future__ import annotations

import os
import queue
import threading
from pathlib import Path

import customtkinter as ctk
from tkinter import filedialog, messagebox

import core

# ---------------------------------------------------------------- tema
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

ACCENT = "#3b82f6"       # azul
ACCENT_HOVER = "#2563eb"
OK = "#22c55e"
WARN = "#f59e0b"
DANGER = "#ef4444"
DANGER_HOVER = "#dc2626"
CARD = "#1e232b"
CARD_SEL = "#2b3644"
BG = "#15181e"
MUTED = "#8b95a5"
CONSOLE_BG = "#0d0f13"

FONT = "Segoe UI"

ROLLBACK_LABELS = {
    "auto": ("Automático", OK),
    "ask": ("Pergunta antes", WARN),
    "manual": ("Manual", MUTED),
}


class ProfileCard(ctk.CTkFrame):
    """Cartão clicável de um perfil na sidebar."""

    def __init__(self, master, profile: core.Profile, on_click):
        super().__init__(master, fg_color=CARD, corner_radius=10)
        self.profile = profile
        self.on_click = on_click
        self.selected = False

        self.grid_columnconfigure(0, weight=1)

        self.name_lbl = ctk.CTkLabel(
            self, text=profile.name, font=(FONT, 15, "bold"),
            anchor="w", justify="left")
        self.name_lbl.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 0))

        target = profile.bare_repo or "(sem destino)"
        if len(target) > 34:
            target = "…" + target[-33:]
        self.sub_lbl = ctk.CTkLabel(
            self, text=target, font=(FONT, 11), text_color=MUTED,
            anchor="w", justify="left")
        self.sub_lbl.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 4))

        rb_text, rb_color = ROLLBACK_LABELS.get(profile.rollback_mode, ("?", MUTED))
        self.badge = ctk.CTkLabel(
            self, text=f"  {profile.branch}  ·  rollback: {rb_text}  ",
            font=(FONT, 10), text_color=rb_color, anchor="w")
        self.badge.grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 10))

        for w in (self, self.name_lbl, self.sub_lbl, self.badge):
            w.bind("<Button-1>", lambda _e: self.on_click(self.profile))
            w.bind("<Enter>", self._on_enter)
            w.bind("<Leave>", self._on_leave)

    def set_selected(self, value: bool):
        self.selected = value
        self.configure(fg_color=CARD_SEL if value else CARD)

    def _on_enter(self, _e):
        if not self.selected:
            self.configure(fg_color="#252c37")

    def _on_leave(self, _e):
        if not self.selected:
            self.configure(fg_color=CARD)


class ProfileEditor(ctk.CTkToplevel):
    """Janela modal para criar/editar perfil."""

    def __init__(self, master, profile: core.Profile | None, on_saved, editing=None):
        super().__init__(master)
        self.on_saved = on_saved
        self.editing = (profile is not None) if editing is None else editing
        self.profile = profile or core.Profile(core.PROFILES_DIR / "novo.conf")

        self.title("Editar perfil" if self.editing else "Novo perfil")
        self.geometry("560x620")
        self.configure(fg_color=BG)
        self.transient(master)
        self.after(50, self.grab_set)
        self.resizable(False, False)

        wrap = ctk.CTkScrollableFrame(self, fg_color="transparent")
        wrap.pack(fill="both", expand=True, padx=24, pady=20)

        title = "Editar perfil" if self.editing else "Novo perfil de deploy"
        ctk.CTkLabel(wrap, text=title, font=(FONT, 22, "bold")).pack(anchor="w", pady=(0, 16))

        self.name_var = ctk.StringVar(value=self.profile.name if self.editing else "")
        self._field(wrap, "Nome do perfil", self.name_var,
                    disabled=self.editing, placeholder="ex: producao, staging")

        self.bare_var = ctk.StringVar(value=self.profile.bare_repo)
        self._field(wrap, "Repositório bare (destino do push)", self.bare_var,
                    placeholder="/srv/repos/app.git  ou  user@host:/srv/repos/app.git",
                    browse=self._browse_bare,
                    hint="Local (caminho) ou remoto (usuário@servidor:/caminho)")

        self.work_var = ctk.StringVar(value=self.profile.work_tree)
        self._field(wrap, "Diretório de deploy (work-tree)", self.work_var,
                    placeholder="onde os arquivos ficam publicados",
                    browse=self._browse_work)

        row = ctk.CTkFrame(wrap, fg_color="transparent")
        row.pack(fill="x", pady=(4, 0))
        row.grid_columnconfigure((0, 1), weight=1)

        self.branch_var = ctk.StringVar(value=self.profile.branch or "main")
        self._field(row, "Branch", self.branch_var, grid=(0, 0))

        self.keep_var = ctk.StringVar(value=self.profile.keep or "10")
        self._field(row, "Backups a manter", self.keep_var, grid=(0, 1))

        self.build_var = ctk.StringVar(value=self.profile.build_cmd)
        self._field(wrap, "Comando de build (roda em staging, antes de publicar)",
                    self.build_var,
                    placeholder="npm ci && npm run build",
                    hint="Se falhar aqui, a produção NÃO é tocada (deploy seguro).")

        self.cmd_var = ctk.StringVar(value=self.profile.deploy_cmd)
        self._field(wrap, "Comando pós-deploy (roda já publicado)", self.cmd_var,
                    placeholder="pm2 restart app",
                    hint="Restart/migração após a troca. Se falhar, vale o modo de rollback.")

        self.publish_var = ctk.StringVar(value=self.profile.publish_dir)
        self._field(wrap, "Subpasta a publicar (opcional)", self.publish_var,
                    placeholder="publish  ·  dist  ·  publish/wwwroot",
                    hint="Só o que o build gera. Vazio = publica a árvore inteira (ASPX/estático).")

        ctk.CTkLabel(wrap, text="Rollback em caso de falha",
                     font=(FONT, 13, "bold")).pack(anchor="w", pady=(14, 2))
        self.rb_var = ctk.StringVar(value=self.profile.rollback_mode or "ask")
        seg = ctk.CTkSegmentedButton(
            wrap, values=["Automático", "Pergunta antes", "Manual"],
            command=self._on_seg)
        seg.pack(fill="x", pady=(2, 2))
        seg.set({"auto": "Automático", "ask": "Pergunta antes",
                 "manual": "Manual"}[self.rb_var.get()])
        self._seg = seg
        self.rb_hint = ctk.CTkLabel(wrap, text="", font=(FONT, 11), text_color=MUTED,
                                    anchor="w", justify="left")
        self.rb_hint.pack(anchor="w", pady=(0, 10))
        self._update_rb_hint()

        btns = ctk.CTkFrame(wrap, fg_color="transparent")
        btns.pack(fill="x", pady=(10, 0))
        self.save_btn = ctk.CTkButton(btns, text="Salvar", height=40, font=(FONT, 14, "bold"),
                                      fg_color=ACCENT, hover_color=ACCENT_HOVER,
                                      command=self._save)
        self.save_btn.pack(side="right")
        ctk.CTkButton(btns, text="Cancelar", height=40, fg_color="transparent",
                      border_width=1, border_color=MUTED, text_color=MUTED,
                      hover_color=CARD, command=self.destroy).pack(side="right", padx=(0, 10))

        self.status_lbl = ctk.CTkLabel(wrap, text="", font=(FONT, 12), text_color=MUTED)
        self.status_lbl.pack(anchor="w", pady=(10, 0))

    def _field(self, master, label, var, placeholder="", disabled=False,
               browse=None, hint=None, grid=None):
        if grid is None:
            frame = ctk.CTkFrame(master, fg_color="transparent")
            frame.pack(fill="x", pady=(8, 0))
        else:
            frame = ctk.CTkFrame(master, fg_color="transparent")
            frame.grid(row=grid[0], column=grid[1], sticky="ew",
                       padx=(0 if grid[1] == 0 else 8, 8 if grid[1] == 0 else 0))
        ctk.CTkLabel(frame, text=label, font=(FONT, 13, "bold")).pack(anchor="w")
        inner = ctk.CTkFrame(frame, fg_color="transparent")
        inner.pack(fill="x")
        entry = ctk.CTkEntry(inner, textvariable=var, height=38, font=(FONT, 13),
                             placeholder_text=placeholder)
        entry.pack(side="left", fill="x", expand=True)
        if disabled:
            entry.configure(state="disabled")
        if browse:
            ctk.CTkButton(inner, text="…", width=40, height=38,
                          fg_color=CARD, hover_color=CARD_SEL,
                          command=browse).pack(side="left", padx=(8, 0))
        if hint:
            ctk.CTkLabel(frame, text=hint, font=(FONT, 11),
                         text_color=MUTED, anchor="w").pack(anchor="w", pady=(2, 0))

    def _on_seg(self, _value):
        self._update_rb_hint()

    def _seg_to_mode(self):
        return {"Automático": "auto", "Pergunta antes": "ask", "Manual": "manual"}[self._seg.get()]

    def _update_rb_hint(self):
        hints = {
            "auto": "Se o deploy falhar, restaura o backup anterior automaticamente.",
            "ask": "Se falhar, a interface pergunta se você quer reverter (recomendado).",
            "manual": "Nunca reverte sozinho — você decide usando o botão Rollback.",
        }
        self.rb_hint.configure(text=hints[self._seg_to_mode()])

    def _browse_bare(self):
        d = filedialog.askdirectory(title="Pasta do repositório bare")
        if d:
            self.bare_var.set(d)

    def _browse_work(self):
        d = filedialog.askdirectory(title="Pasta de deploy (work-tree)")
        if d:
            self.work_var.set(d)

    def _save(self):
        name = self.name_var.get().strip()
        if not name:
            self._error("Informe o nome do perfil.")
            return
        if not core.valid_profile_name(name):
            self._error("Nome inválido: use apenas letras, números, ponto, hífen e _.")
            return
        target = core.PROFILES_DIR / f"{name}.conf"
        if not self.editing and target.exists():
            self._error(f"Já existe um perfil chamado '{name}'.")
            return
        bare = self.bare_var.get().strip()
        work = self.work_var.get().strip()
        if not bare or not work:
            self._error("Preencha o repositório bare e o diretório de deploy.")
            return

        self.profile.path = target
        self.profile.name = name
        self.profile.bare_repo = bare
        self.profile.work_tree = work
        self.profile.branch = self.branch_var.get().strip() or "main"
        self.profile.keep = self.keep_var.get().strip() or "10"
        self.profile.build_cmd = self.build_var.get().strip()
        self.profile.deploy_cmd = self.cmd_var.get().strip()
        self.profile.publish_dir = self.publish_var.get().strip()
        self.profile.rollback_mode = self._seg_to_mode()

        self.save_btn.configure(state="disabled", text="Configurando…")
        self.status_lbl.configure(text="Preparando repositório e hooks…", text_color=MUTED)

        def worker():
            try:
                core.setup_bare_repo(self.profile)
                self.profile.save()
                self.after(0, self._done_ok)
            except Exception as ex:  # noqa: BLE001
                self.after(0, lambda: self._done_err(str(ex)))

        threading.Thread(target=worker, daemon=True).start()

    def _done_ok(self):
        if self.on_saved:
            self.on_saved(self.profile.name)
        self.destroy()

    def _done_err(self, msg):
        self.save_btn.configure(state="normal", text="Salvar")
        self._error(f"Falha ao configurar: {msg}")

    def _error(self, msg):
        self.status_lbl.configure(text=msg, text_color=DANGER)


class RollbackDialog(ctk.CTkToplevel):
    def __init__(self, master, profile: core.Profile, on_pick):
        super().__init__(master)
        self.profile = profile
        self.on_pick = on_pick
        self.title(f"Rollback — {profile.name}")
        self.geometry("520x520")
        self.configure(fg_color=BG)
        self.transient(master)
        self.after(50, self.grab_set)

        ctk.CTkLabel(self, text="Escolha um backup para restaurar",
                     font=(FONT, 20, "bold")).pack(anchor="w", padx=24, pady=(20, 2))
        ctk.CTkLabel(self, text="Do mais recente para o mais antigo. Um backup de segurança "
                                "do estado atual é criado antes de restaurar.",
                     font=(FONT, 12), text_color=MUTED, justify="left",
                     wraplength=470).pack(anchor="w", padx=24, pady=(0, 12))

        self.list_frame = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self.list_frame.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        self.selected = None
        self.cards = []

        infos = core.backup_info(profile)
        if not infos:
            ctk.CTkLabel(self.list_frame, text="Nenhum backup disponível.",
                         font=(FONT, 13), text_color=MUTED).pack(pady=20)
        for info in infos:
            self._add_card(info)

        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=24, pady=(0, 18))
        self.restore_btn = ctk.CTkButton(bar, text="Restaurar", height=40,
                                         font=(FONT, 14, "bold"), state="disabled",
                                         fg_color=ACCENT, hover_color=ACCENT_HOVER,
                                         command=self._confirm)
        self.restore_btn.pack(side="right")
        ctk.CTkButton(bar, text="Cancelar", height=40, fg_color="transparent",
                      border_width=1, border_color=MUTED, text_color=MUTED,
                      hover_color=CARD, command=self.destroy).pack(side="right", padx=(0, 10))

    def _add_card(self, info):
        card = ctk.CTkFrame(self.list_frame, fg_color=CARD, corner_radius=8)
        card.pack(fill="x", pady=4)
        card.grid_columnconfigure(0, weight=1)
        name = ctk.CTkLabel(card, text=info["name"], font=(FONT, 13, "bold"), anchor="w")
        name.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 0))
        meta = f'{info["mtime"]}   ·   {info["size"]}' if info["mtime"] else info["size"]
        sub = ctk.CTkLabel(card, text=meta, font=(FONT, 11), text_color=MUTED, anchor="w")
        sub.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 8))

        def pick(_e=None, c=card, n=info["name"]):
            self.selected = n
            for other in self.cards:
                other.configure(fg_color=CARD, border_width=0)
            c.configure(fg_color=CARD_SEL, border_width=2, border_color=ACCENT)
            self.restore_btn.configure(state="normal")

        for w in (card, name, sub):
            w.bind("<Button-1>", pick)
        self.cards.append(card)

    def _confirm(self):
        if not self.selected:
            return
        if not messagebox.askyesno(
                "Confirmar rollback",
                f"Restaurar '{self.selected}'?\n\nIsso sobrescreve o diretório de deploy:\n"
                f"{self.profile.work_tree}", parent=self):
            return
        name = self.selected
        self.destroy()
        self.on_pick(name)


class TemplateDialog(ctk.CTkToplevel):
    """Escolha de um perfil-modelo pronto (stack × ambiente)."""

    def __init__(self, master, on_pick):
        super().__init__(master)
        self.on_pick = on_pick
        self.title("Novo perfil a partir de modelo")
        self.geometry("620x560")
        self.configure(fg_color=BG)
        self.transient(master)
        self.after(50, self.grab_set)

        ctk.CTkLabel(self, text="Escolha um modelo",
                     font=(FONT, 22, "bold")).pack(anchor="w", padx=24, pady=(20, 2))
        ctk.CTkLabel(self, text="Modelos prontos por stack e ambiente. Depois você informa "
                                "os caminhos e pode editar tudo.",
                     font=(FONT, 12), text_color=MUTED, justify="left",
                     wraplength=560).pack(anchor="w", padx=24, pady=(0, 12))

        lst = ctk.CTkScrollableFrame(self, fg_color="transparent")
        lst.pack(fill="both", expand=True, padx=16, pady=(0, 16))

        templates = core.list_templates()
        if not templates:
            ctk.CTkLabel(lst, text="Nenhum modelo encontrado em templates/.",
                         font=(FONT, 13), text_color=MUTED).pack(pady=20)
        for t in templates:
            self._card(lst, t)

    def _card(self, parent, t):
        card = ctk.CTkFrame(parent, fg_color=CARD, corner_radius=10)
        card.pack(fill="x", pady=5)
        card.grid_columnconfigure(0, weight=1)
        title = ctk.CTkLabel(card, text=t["_id"], font=(FONT, 14, "bold"), anchor="w")
        title.grid(row=0, column=0, sticky="ew", padx=12, pady=(9, 0))
        desc = ctk.CTkLabel(card, text=t.get("DESCRIPTION", ""), font=(FONT, 11),
                            text_color=MUTED, anchor="w", justify="left", wraplength=520)
        desc.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 4))
        meta = f"branch: {t.get('BRANCH','main')}   ·   publica: {t.get('PUBLISH_DIR') or 'árvore inteira'}   ·   rollback: {t.get('ROLLBACK_MODE','ask')}"
        ctk.CTkLabel(card, text=meta, font=(FONT, 10), text_color=ACCENT,
                     anchor="w").grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 9))

        def pick(_e=None, tid=t["_id"]):
            self.destroy()
            self.on_pick(tid)
        for w in (card, title, desc):
            w.bind("<Button-1>", pick)


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("git-deploy")
        self.geometry("1080x720")
        self.minsize(920, 620)
        self.configure(fg_color=BG)

        self.current: core.Profile | None = None
        self.cards: dict[str, ProfileCard] = {}

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._build_sidebar()
        self._build_main()
        self.refresh_profiles()

        # relê os perfis do disco quando a janela volta ao foco, para que perfis
        # criados por fora (CLI/.exe) apareçam sem precisar reabrir o programa.
        self._known = self._profile_names_on_disk()
        self.bind("<FocusIn>", self._on_focus_in)

    def _profile_names_on_disk(self):
        return {p.name for p in core.Profile.list_all()}

    def _on_focus_in(self, _evt=None):
        current = self._profile_names_on_disk()
        if current != getattr(self, "_known", set()):
            self._known = current
            keep = self.current.name if self.current else None
            self.refresh_profiles(select_name=keep)

    # ------------------------------------------------ sidebar
    def _build_sidebar(self):
        side = ctk.CTkFrame(self, width=290, corner_radius=0, fg_color="#0f1319")
        side.grid(row=0, column=0, sticky="nsw")
        side.grid_propagate(False)
        side.grid_rowconfigure(2, weight=1)

        header = ctk.CTkFrame(side, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=(22, 4))
        ctk.CTkLabel(header, text="🚀  git-deploy", font=(FONT, 22, "bold")).pack(anchor="w")
        ctk.CTkLabel(header, text="Deploy com backup e rollback",
                     font=(FONT, 12), text_color=MUTED).pack(anchor="w")

        new_row = ctk.CTkFrame(side, fg_color="transparent")
        new_row.grid(row=1, column=0, sticky="ew", padx=20, pady=14)
        new_row.grid_columnconfigure(0, weight=1)
        ctk.CTkButton(new_row, text="+  Novo perfil", height=42, font=(FONT, 14, "bold"),
                      fg_color=ACCENT, hover_color=ACCENT_HOVER,
                      command=self._new_profile).grid(row=0, column=0, sticky="ew")
        ctk.CTkButton(new_row, text="📄 Modelo", width=90, height=42, font=(FONT, 13),
                      fg_color=CARD_SEL, hover_color="#374151",
                      command=self._new_from_template).grid(row=0, column=1, padx=(8, 0))

        self.cards_frame = ctk.CTkScrollableFrame(side, fg_color="transparent",
                                                  label_text="")
        self.cards_frame.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 10))

        ctk.CTkLabel(side, text="Compatível com o CLI e o .exe",
                     font=(FONT, 10), text_color=MUTED).grid(row=3, column=0, pady=(0, 12))

    # ------------------------------------------------ main
    def _build_main(self):
        main = ctk.CTkFrame(self, fg_color="transparent")
        main.grid(row=0, column=1, sticky="nsew", padx=24, pady=20)
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(3, weight=1)

        # header do perfil
        head = ctk.CTkFrame(main, fg_color=CARD, corner_radius=14)
        head.grid(row=0, column=0, sticky="ew")
        head.grid_columnconfigure(0, weight=1)

        self.title_lbl = ctk.CTkLabel(head, text="Selecione um perfil",
                                      font=(FONT, 24, "bold"), anchor="w")
        self.title_lbl.grid(row=0, column=0, sticky="w", padx=20, pady=(16, 2))
        self.detail_lbl = ctk.CTkLabel(head, text="Crie um perfil para começar.",
                                       font=(FONT, 13), text_color=MUTED,
                                       anchor="w", justify="left")
        self.detail_lbl.grid(row=1, column=0, sticky="w", padx=20, pady=(0, 16))

        actions = ctk.CTkFrame(head, fg_color="transparent")
        actions.grid(row=0, column=1, rowspan=2, sticky="e", padx=16)
        self.edit_btn = ctk.CTkButton(actions, text="Editar", width=90, height=34,
                                      fg_color=CARD_SEL, hover_color="#374151",
                                      state="disabled", command=self._edit_profile)
        self.edit_btn.pack(side="left", padx=4)
        self.del_btn = ctk.CTkButton(actions, text="Excluir", width=90, height=34,
                                     fg_color="transparent", border_width=1,
                                     border_color=DANGER, text_color=DANGER,
                                     hover_color="#2a1416", state="disabled",
                                     command=self._delete_profile)
        self.del_btn.pack(side="left", padx=4)

        # seção de deploy
        deploy = ctk.CTkFrame(main, fg_color=CARD, corner_radius=14)
        deploy.grid(row=1, column=0, sticky="ew", pady=(16, 0))
        deploy.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(deploy, text="Pasta do seu projeto (onde você edita o código)",
                     font=(FONT, 13, "bold")).grid(row=0, column=0, sticky="w",
                                                   padx=20, pady=(16, 2))
        src_row = ctk.CTkFrame(deploy, fg_color="transparent")
        src_row.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 4))
        src_row.grid_columnconfigure(0, weight=1)
        self.source_var = ctk.StringVar(value="")
        ctk.CTkEntry(src_row, textvariable=self.source_var, height=38,
                     font=(FONT, 13),
                     placeholder_text="clique em Procurar… e escolha sua pasta com .git"
                     ).grid(row=0, column=0, sticky="ew")
        ctk.CTkButton(src_row, text="Procurar…", width=100, height=38,
                      fg_color=CARD_SEL, hover_color="#374151",
                      command=self._browse_source).grid(row=0, column=1, padx=(8, 0))

        btn_row = ctk.CTkFrame(deploy, fg_color="transparent")
        btn_row.grid(row=2, column=0, sticky="ew", padx=20, pady=(6, 4))
        self.deploy_btn = ctk.CTkButton(btn_row, text="⬆  Fazer deploy", height=44,
                                        font=(FONT, 15, "bold"), fg_color=ACCENT,
                                        hover_color=ACCENT_HOVER, state="disabled",
                                        command=self._start_deploy)
        self.deploy_btn.pack(side="left")
        self.rollback_btn = ctk.CTkButton(btn_row, text="↩  Rollback", height=44,
                                          font=(FONT, 14), fg_color="transparent",
                                          border_width=1, border_color=WARN,
                                          text_color=WARN, hover_color="#2a2416",
                                          state="disabled", command=self._open_rollback)
        self.rollback_btn.pack(side="left", padx=(10, 0))
        self.status_chip = ctk.CTkLabel(btn_row, text="", font=(FONT, 13, "bold"))
        self.status_chip.pack(side="left", padx=16)

        self.progress = ctk.CTkProgressBar(deploy, height=14, corner_radius=7,
                                           progress_color=ACCENT)
        self.progress.grid(row=3, column=0, sticky="ew", padx=20, pady=(6, 4))
        self.progress.set(0)
        self.progress_lbl = ctk.CTkLabel(deploy, text="", font=(FONT, 11),
                                         text_color=MUTED, anchor="w")
        self.progress_lbl.grid(row=4, column=0, sticky="w", padx=20, pady=(0, 14))

        # console de log
        ctk.CTkLabel(main, text="Log", font=(FONT, 14, "bold")).grid(
            row=2, column=0, sticky="w", pady=(16, 4))
        self.log = ctk.CTkTextbox(main, fg_color=CONSOLE_BG, corner_radius=12,
                                  font=("Consolas", 12), text_color="#d7dde5",
                                  wrap="word")
        self.log.grid(row=3, column=0, sticky="nsew")
        self.log.configure(state="disabled")

    # ------------------------------------------------ perfis
    def refresh_profiles(self, select_name: str | None = None):
        for c in self.cards.values():
            c.destroy()
        self.cards.clear()

        profiles = core.Profile.list_all()
        if not profiles:
            empty = ctk.CTkLabel(self.cards_frame,
                                 text="Nenhum perfil ainda.\nClique em “+ Novo perfil”.",
                                 font=(FONT, 12), text_color=MUTED, justify="center")
            empty.pack(pady=30)
            self.cards["__empty__"] = empty

        for p in profiles:
            card = ProfileCard(self.cards_frame, p, self._select_profile)
            card.pack(fill="x", pady=5, padx=2)
            self.cards[p.name] = card

        if select_name and select_name in self.cards:
            self._select_profile(core.Profile(core.PROFILES_DIR / f"{select_name}.conf"))
        elif self.current and self.current.name in self.cards:
            self._select_profile(self.current)

    def _select_profile(self, profile: core.Profile):
        self.current = profile
        for name, c in self.cards.items():
            if isinstance(c, ProfileCard):
                c.set_selected(name == profile.name)

        self.title_lbl.configure(text=profile.name)
        rb_text, _ = ROLLBACK_LABELS.get(profile.rollback_mode, ("?", MUTED))
        detail = (f"📦  {profile.bare_repo}\n"
                  f"📂  {profile.work_tree}\n"
                  f"🌿  branch {profile.branch}    ·    "
                  f"🗄  mantém {profile.keep} backups    ·    ↩ rollback: {rb_text}")
        if profile.build_cmd:
            detail += f"\n🔨  build: {profile.build_cmd}"
        if profile.deploy_cmd:
            detail += f"\n⚙  pós-deploy: {profile.deploy_cmd}"
        self.detail_lbl.configure(text=detail)

        # reflete a origem (pasta de trabalho) guardada no perfil (ou limpa)
        self.source_var.set(getattr(profile, "source_dir", "") or "")

        for b in (self.edit_btn, self.del_btn, self.deploy_btn, self.rollback_btn):
            b.configure(state="normal")
        self.status_chip.configure(text="")

    def _new_profile(self):
        ProfileEditor(self, None, on_saved=lambda n: self.refresh_profiles(select_name=n))

    def _new_from_template(self):
        TemplateDialog(self, on_pick=self._open_editor_from_template)

    def _open_editor_from_template(self, template_id: str):
        prof = core.profile_from_template(template_id, "", "", "")
        ProfileEditor(self, prof, editing=False,
                      on_saved=lambda n: self.refresh_profiles(select_name=n))

    def _edit_profile(self):
        if self.current:
            ProfileEditor(self, self.current,
                          on_saved=lambda n: self.refresh_profiles(select_name=n))

    def _delete_profile(self):
        p = self.current
        if not p:
            return
        if not messagebox.askyesno("Excluir perfil", f"Excluir o perfil '{p.name}'?"):
            return
        wipe = messagebox.askyesno(
            "Apagar repositório?",
            f"Também apagar o repositório bare e TODOS os backups em:\n{p.bare_repo}\n\n"
            "Essa ação é irreversível. (Não = mantém os arquivos, remove só o perfil)")
        if wipe:
            try:
                if core.is_remote(p.bare_repo):
                    core.run(["ssh", core.remote_host(p.bare_repo),
                              f"rm -rf '{core.remote_path(p.bare_repo)}'"])
                else:
                    import shutil
                    shutil.rmtree(p.bare_repo, ignore_errors=True)
            except Exception as ex:  # noqa: BLE001
                messagebox.showerror("Erro", f"Falha ao apagar repositório: {ex}")
        p.path.unlink(missing_ok=True)
        self.current = None
        self.title_lbl.configure(text="Selecione um perfil")
        self.detail_lbl.configure(text="Crie um perfil para começar.")
        for b in (self.edit_btn, self.del_btn, self.deploy_btn, self.rollback_btn):
            b.configure(state="disabled")
        self.refresh_profiles()

    # ------------------------------------------------ deploy
    def _browse_source(self):
        d = filedialog.askdirectory(title="Repositório git a publicar")
        if d:
            self.source_var.set(d)

    def _log(self, text: str):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _clear_log(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def _start_deploy(self):
        if not self.current:
            return
        src = self.source_var.get().strip()
        if not core.is_git_repo(src):
            messagebox.showerror("Origem inválida",
                                 "Escolha uma pasta que seja um repositório git válido "
                                 "(que contenha .git).")
            return

        # guarda a origem no perfil para lembrar da próxima vez
        if getattr(self.current, "source_dir", "") != src:
            self.current.source_dir = src
            try:
                self.current.save()
            except Exception:
                pass

        self._clear_log()
        self.progress.set(0)
        self.progress_lbl.configure(text="Iniciando…")
        self.status_chip.configure(text="⏳ em andamento", text_color=ACCENT)
        self.deploy_btn.configure(state="disabled", text="Publicando…")

        q: queue.Queue = queue.Queue()
        core.DeployWorker(src, self.current, q).start()
        self.after(80, self._poll, q, self.current)

    def _poll(self, q: queue.Queue, profile: core.Profile):
        try:
            while True:
                kind, payload = q.get_nowait()
                if kind == "log":
                    self._log(payload)
                elif kind == "progress":
                    self.progress.set(payload / 100)
                    self.progress_lbl.configure(text=f"{payload}%")
                elif kind == "error":
                    self._finish(profile, ok=False, error=payload)
                    return
                elif kind == "done":
                    self._on_done(profile, payload)
                    return
        except queue.Empty:
            pass
        self.after(80, self._poll, q, profile)

    def _finish(self, profile, ok, error=None):
        self.deploy_btn.configure(state="normal", text="⬆  Fazer deploy")
        if error:
            self._log(f"ERRO: {error}")
            self.status_chip.configure(text="✘ erro", text_color=DANGER)
            messagebox.showerror("Erro no deploy", error)

    def _on_done(self, profile: core.Profile, status: dict):
        self.deploy_btn.configure(state="normal", text="⬆  Fazer deploy")

        author = status.get("AUTHOR")
        deployer = status.get("DEPLOYER")
        if author or deployer:
            commit = status.get("COMMIT", "?")
            self._log(f"👤 commit {commit} · autor: {author or '?'} · "
                      f"merge por: {status.get('MERGED_BY') or '?'} · "
                      f"deploy por: {deployer or '?'}")

        if status.get("STATUS") == "ok":
            self.progress.set(1)
            self.progress_lbl.configure(text="100% — concluído")
            self.status_chip.configure(text="✔ sucesso", text_color=OK)
            self._log("✔ Deploy concluído com sucesso.")
            return

        self._log("✘ Deploy FALHOU.")

        # Build falhou em staging: produção nunca foi tocada, sem backup para oferecer.
        if status.get("LIVE_OK") == "yes" and not status.get("BACKUP"):
            self.status_chip.configure(text="✘ falhou (prod. intacta)", text_color=WARN)
            self._log("✔ Produção intacta — a falha ocorreu no build, antes de publicar.")
            messagebox.showwarning(
                "Deploy falhou (produção intacta)",
                "O deploy falhou durante o build, em área isolada.\n\n"
                "A versão publicada NÃO foi alterada — nada quebrou em produção.")
            return

        self.status_chip.configure(text="✘ falhou", text_color=DANGER)

        if status.get("AUTO_ROLLED_BACK") == "yes":
            self._log("↩ Backup anterior restaurado automaticamente (modo auto).")
            messagebox.showwarning("Deploy falhou",
                                   "O deploy falhou, mas o backup anterior já foi "
                                   "restaurado automaticamente.")
            return

        backup = status.get("BACKUP", "")
        if not backup:
            self._log("Não havia backup anterior para restaurar.")
            messagebox.showwarning("Deploy falhou",
                                   "O deploy falhou e não havia backup anterior "
                                   "(provavelmente era o primeiro deploy).")
            return

        backup_name = Path(backup).name
        mode = status.get("ROLLBACK_MODE", profile.rollback_mode)
        if mode == "ask":
            if messagebox.askyesno(
                    "Deploy falhou",
                    f"O deploy falhou.\n\nBackup disponível: {backup_name}\n\n"
                    "Deseja reverter para esse backup agora?"):
                self._run_rollback(profile, backup_name)
            else:
                self._log("Você optou por não reverter agora. "
                          "Use o botão Rollback quando quiser.")
        else:
            self._log(f"Modo manual — backup disponível: {backup_name}. "
                      "Use o botão Rollback para restaurar.")

    # ------------------------------------------------ rollback
    def _open_rollback(self):
        if self.current:
            RollbackDialog(self, self.current,
                           on_pick=lambda name: self._run_rollback(self.current, name))

    def _run_rollback(self, profile: core.Profile, backup_name: str):
        self._log(f"↩ Restaurando {backup_name} …")
        self.status_chip.configure(text="↩ revertendo", text_color=WARN)

        def worker():
            try:
                core.do_rollback(profile, backup_name,
                                 log=lambda m: self.after(0, lambda: self._log(m)))
                self.after(0, lambda: (self.status_chip.configure(text="✔ revertido",
                                                                  text_color=OK),
                                       messagebox.showinfo("Rollback",
                                                           "Rollback concluído com sucesso.")))
            except Exception as ex:  # noqa: BLE001
                self.after(0, lambda: (self.status_chip.configure(text="✘ erro",
                                                                  text_color=DANGER),
                                       messagebox.showerror("Erro no rollback", str(ex))))

        threading.Thread(target=worker, daemon=True).start()


def main():
    App().mainloop()


if __name__ == "__main__":
    main()
