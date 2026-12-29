"""Create a real approved commit, only inside a disposable SDK test fixture."""
from pathlib import Path
import os
import subprocess
import tempfile


def approve(project, destination, run="test"):
    project = Path(project).resolve()
    base = next((p for p in project.parents if (p / "naxus.workspace.toml").is_file()), project)
    assert Path(tempfile.gettempdir()).resolve() in base.parents, base
    owned = base / ".git/naxus-fixture"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def git(*args):
        return subprocess.check_output(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                                        "-c", "core.hooksPath=/dev/null", *args], cwd=base, env=env, text=True).strip()

    if not owned.exists():
        assert not (base / ".git").exists()
        git("init", "-q")
        owned.touch()
    git("add", "-Af", "--", ".", ":(exclude,glob)**/.naxus/**", ":(exclude,glob)**/out/**")
    git("commit", "-qm", "fixture", "--allow-empty")
    return ("publish", "--to", destination, "--commit", git("rev-parse", "HEAD"), "--run", run)
