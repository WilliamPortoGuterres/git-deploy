# -*- coding: utf-8 -*-
"""Testes de cenário REAIS para .NET (Razor/Blazor) e ASPX/WebForms.

Fazem 'dotnet publish' de verdade através do pipeline de deploy do git-deploy,
provando que os perfis-modelo funcionam ponta a ponta.

Requer o SDK .NET instalado. Se 'dotnet' não existir, os testes .NET são pulados
(o teste ASPX, que não precisa de build, sempre roda).

Rodar:  python tests/test_dotnet_scenarios.py
"""
import sys
import shutil
import tempfile
import subprocess
import queue
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "gui"))
import core  # noqa: E402

PASS, FAIL, SKIP = 0, 0, 0


def check(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {label}")
    else:
        FAIL += 1
        print(f"  [FALHA] {label}")


def have_dotnet():
    try:
        return subprocess.run(["dotnet", "--version"], capture_output=True).returncode == 0
    except Exception:
        return False


def git(a, c):
    return subprocess.run(["git"] + a, cwd=c, capture_output=True, text=True)


def deploy(src, p):
    q = queue.Queue()
    core.DeployWorker(str(src), p, q).run()
    st = None
    while not q.empty():
        k, v = q.get()
        if k == "done":
            st = v
        elif k == "error":
            raise RuntimeError(v)
    return st


def init_repo(src):
    git(["init", "-q"], src)
    git(["config", "user.email", "t@t"], src)
    git(["config", "user.name", "t"], src)
    git(["add", "."], src)
    git(["commit", "-q", "-m", "init"], src)
    git(["branch", "-m", "main"], src)


def scenario(template_id, project_cmd, name, checks_fn, timeout_note=""):
    tmp = Path(tempfile.mkdtemp())
    try:
        src = tmp / "proj"
        print(f"  criando projeto real: {' '.join(project_cmd)} {timeout_note}")
        r = subprocess.run(project_cmd + [str(src)], capture_output=True, text=True)
        if r.returncode != 0:
            print(f"  [SKIP] dotnet new falhou: {r.stderr[-300:]}")
            return "skip"
        (src / ".gitignore").write_text("bin/\nobj/\npublish/\n")
        init_repo(src)
        p = core.profile_from_template(template_id, name, str(tmp / "p.git"), str(tmp / "live"))
        core.setup_bare_repo(p)
        p.save()
        t0 = time.time()
        st = deploy(src, p)
        print(f"  deploy status={st.get('STATUS')} em {time.time()-t0:.0f}s")
        check(st.get("STATUS") == "ok", f"{name}: deploy ok")
        checks_fn(Path(p.work_tree))
        core.PROFILES_DIR.joinpath(f"{name}.conf").unlink(missing_ok=True)
        return "ok"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_razor():
    print("\n== Razor / ASP.NET Core (dotnet publish real) ==")

    def checks(wt):
        check(bool(list(wt.glob("*.dll"))), "publicou binários (.dll)")
        check((wt / "appsettings.json").exists(), "publicou appsettings.json")
        check((wt / "web.config").exists(), "publicou web.config (p/ IIS)")
        check(not list(wt.glob("*.csproj")), "NÃO publicou código-fonte (.csproj)")

    scenario("razor-aspnetcore-prod", ["dotnet", "new", "webapp", "--no-https", "-o"],
             "_sc_razor", checks, "(~20s)")


def test_blazor():
    print("\n== Blazor WASM (dotnet publish real, só estáticos) ==")

    def checks(wt):
        check((wt / "index.html").exists(), "publicou index.html")
        check((wt / "_framework").is_dir(), "publicou _framework/ (runtime wasm)")
        check(bool(list((wt / "_framework").glob("*.wasm")) or
                   list((wt / "_framework").glob("*.js"))),
              "runtime wasm/js presente em _framework")
        check(not list(wt.glob("*.csproj")), "NÃO publicou código-fonte")

    scenario("blazor-wasm-prod", ["dotnet", "new", "blazorwasm", "-o"],
             "_sc_blazor", checks, "(~60s)")


def test_aspx_nofuild():
    print("\n== ASPX / WebForms (xcopy, sem build) ==")
    tmp = Path(tempfile.mkdtemp())
    try:
        src = tmp / "site"
        src.mkdir()
        layout = {
            "Default.aspx": "home", "web.config": "cfg",
            "App_Data/x.xml": "<x/>", "Content/css/site.css": "css",
            "bin/App.dll": "bin", "Views/Home/Index.aspx": "v",
        }
        for rel, c in layout.items():
            f = src / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(c)
        init_repo(src)
        p = core.profile_from_template("aspx-webforms-prod", "_sc_aspx",
                                       str(tmp / "p.git"), str(tmp / "iis"))
        core.setup_bare_repo(p)
        p.save()
        st = deploy(src, p)
        check(st.get("STATUS") == "ok", "ASPX: deploy ok")
        wt = Path(p.work_tree)
        check(all((wt / rel).exists() for rel in layout), "todas as pastas mapeadas publicadas")
        core.PROFILES_DIR.joinpath("_sc_aspx.conf").unlink(missing_ok=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    global SKIP
    test_aspx_nofuild()
    if have_dotnet():
        test_razor()
        test_blazor()
    else:
        SKIP += 1
        print("\n[SKIP] SDK .NET não encontrado — testes Razor/Blazor pulados.")

    print("\n" + "=" * 52)
    print(f"RESULTADO: {PASS} passaram, {FAIL} falharam"
          + (f", {SKIP} grupo(s) pulado(s)" if SKIP else ""))
    print("=" * 52)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
