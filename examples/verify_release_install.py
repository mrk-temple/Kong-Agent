"""Install a local wheel into a new environment and exercise it outside the source tree.

No API keys, model calls, or website visits. Optional extras are installed after base smoke.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile


def main(wheel, output=None):
    wheel = wheel.resolve(strict=True)
    if output is None:
        folder = Path(tempfile.mkdtemp(prefix="kong-release-install-"))
    else:
        folder = output.resolve()
        if folder.is_relative_to(Path(__file__).resolve().parents[1]):
            raise ValueError("Isolated install output must be outside the source checkout")
        folder.mkdir(parents=True, exist_ok=False)
    workspace = folder/"workspace"
    workspace.mkdir()
    env = folder/"venv"
    python = env/"Scripts"/"python.exe" if sys.platform == "win32" else env/"bin"/"python"
    import hashlib
    report = {"wheel":str(wheel), "wheel_sha256":hashlib.sha256(wheel.read_bytes()).hexdigest(),
              "workspace_outside_source_tree":not workspace.is_relative_to(Path(__file__).resolve().parents[1]),
              "checks":[], "scope":"Installed wheel and offline preview; optional host tool launches are outside this smoke test."}
    def run(name, command):
        result = subprocess.run([str(x) for x in command],cwd=workspace,capture_output=True,encoding="utf-8",errors="replace",timeout=240)
        (folder/(name+".log")).write_text(result.stdout+result.stderr,encoding="utf-8")
        report["checks"].append({"name":name,"passed":result.returncode==0})
        (folder/"report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
        print(name+": "+("passed" if result.returncode==0 else "FAILED"),flush=True)
        if result.returncode:
            raise RuntimeError("Clean install check failed: "+name+"; see "+str(folder))
        return result
    # Test the shipped dependency set without running opt-in host tools.
    # Fresh hosted CI may have no interactive ConPTY desktop or matching browser cache.
    lock = Path(__file__).resolve().parents[1]
    constraints = folder / "locked-dependencies.txt"
    exported = subprocess.run(
        ["uv", "export", "--frozen", "--all-extras", "--no-emit-project", "--no-hashes", "--output-file", str(constraints)],
        cwd=lock, capture_output=True, encoding="utf-8", timeout=60,
    )
    if exported.returncode:
        raise RuntimeError("Unable to export release lock constraints")
    install = ["uv", "pip", "install", "--python", python, "--constraint", constraints]
    run("create",["uv","venv","--python",sys.executable,env])
    run("base-install",[*install,wheel])
    run("version",[python,"-I","-m","kong","--version"])
    run("import-origin",[python,"-I","-c","import kong,sys; from pathlib import Path; assert Path(kong.__file__).is_relative_to(Path(sys.prefix)); print(kong.__file__)"])
    run("base-demo",[python,"-I","-m","kong","--global-memory-db",folder/"global.db","demo","--auto-approve"])
    run("summary-artifact",[python,"-I","-c","import json; from pathlib import Path; r=json.loads(next(Path('.kong/reports').glob('*.json')).read_text(encoding='utf-8')); assert r['status']=='completed'; assert len(r['criteria'])==1 and r['criteria'][0]['verified']; files=list(Path('.kong/demos').glob('*/kong-demo.txt')); assert len(files)==1 and files[0].read_text(encoding='utf-8').startswith('Kong\\n'); print('summary verified')"])
    run("extras-install",[*install,str(wheel)+"[local,tui,skills,integrations]"])
    run("local-status",[python,"-I","-m","kong","local","status","--data-root",folder/"local-data"])
    run("bundled-local-ui",[python,"-I","-c",
        "import json; from importlib.resources import files; p=files('kong.local_api'); s=p.joinpath('static/index.html').read_text(encoding='utf-8'); assert '/assets/' in s; assert list(p.joinpath('static/assets').iterdir()); assert json.loads(p.joinpath('source_identity.json').read_text(encoding='utf-8'))['file_count']>0; print('installed local UI and identity verified')"])
    run("tui-import",[python,"-I","-c","from kong.tui.app import KongApp; print('installed TUI import verified')"])
    (workspace/"model.toml").write_text('default_profile="local"\n[profiles.local]\nbase_url="http://127.0.0.1:9/v1"\nmodel="offline-check"\n',encoding="utf-8")
    run("doctor",[python,"-I","-m","kong","--config","model.toml","doctor","--json"])
    run("bundled-skills",[python,"-I","-c",
        "from kong.skills.catalog import SkillCatalog; from kong.tools.defaults import default_registry; from kong.workspace import Workspace; from pathlib import Path; r=default_registry(Workspace(Path.cwd()),allow_process=True); c=r.get('skill_list').catalog; d=c.listing(limit=100); assert len(d['skills'])>=8 and not d['diagnostics']; print('bundled skill catalog verified')"])
    print("Report: "+str(folder/"report.json"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("wheel",type=Path)
    parser.add_argument("--output", type=Path, help="New isolated directory outside the source checkout")
    args = parser.parse_args()
    main(args.wheel, args.output)
