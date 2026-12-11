"""Set up and maintain conda environments for MNE development.

Start it with mne_setup.bat (Windows) or mne_setup.sh (Linux/macOS), which find
your conda installation and run this script with its Python. Without an action
it shows a menu. The actions can also be run directly:

    mne_setup.py create [ENV]    Create a new environment
    mne_setup.py reinstall [ENV] Recreate an environment with the same packages
    mne_setup.py delete [ENV]    Delete environments (several at once)
    mne_setup.py add [ENV]       Install local repositories or GitHub versions
    mne_setup.py update [ENV]    Update all development packages
    mne_setup.py remove [ENV]    Switch development packages back to PyPI
    mne_setup.py refresh [ENV]   Upgrade to the newest compatible versions
    mne_setup.py info [ENV]      Print the MNE system info

ENV is an environment name or path. Local repositories are searched in the
current folder and in the folder that contains mne-dev-setup (both the folders
themselves and their subfolders); use --projects to search other folders.
"""

import argparse
import configparser
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python < 3.11
    tomllib = None

SCRIPT_DIR = Path(__file__).resolve().parent
IS_WINDOWS = os.name == "nt"
DEFAULT_DEV_ENV = "mnedev"
INSPECT_MARKER = "MNE_SETUP_INSPECT:"
QT_VARIANTS = ["PySide6", "PyQt6", "PySide2", "PyQt5"]
# Development environments are created from this file, as in the MNE contributor guide.
ENVIRONMENT_YML_URL = ("https://raw.githubusercontent.com/mne-tools/mne-python/main/"
                       "environment.yml")

# Extras and dependency groups for the editable installation of known packages
# (by distribution name). Each name is installed as an extra or as a dependency
# group (--group), depending on which of the two the project's pyproject.toml
# defines.
EXTRAS = {
    "mne": "full-no-qt,test,doc",
    "mne-qt-browser": "opengl,tests",
    "mne-bids": "full,test,doc",
    "mne-bids-pipeline": "dev,docs",
    "mne-connectivity": "test,doc",
    "mne-features": "test,doc",
    "mne-nodes": "test,docs",
}
# Packages whose repositories get pre-commit hooks installed.
PRE_COMMIT = {"mne", "mne-nodes"}
# Packages that are uninstalled before their editable installation.
UNINSTALL_FIRST = {"mne-qt-browser"}
# GitHub repositories whose name differs from the distribution name.
REPO_TO_DIST = {"mne-python": "mne"}


class SetupError(Exception):
    """An error that stops the current action."""


# --------------------------------------------------------------------------- #
# Console helpers
# --------------------------------------------------------------------------- #

def say(text=""):
    print(text, flush=True)


def heading(text):
    say()
    say("=" * 60)
    say(text)
    say("=" * 60)


def ask(prompt, default=""):
    suffix = f" [{default}]" if default else ""
    answer = input(f"{prompt}{suffix}: ").strip()
    return answer or default


def ask_yes_no(prompt, default=True):
    hint = "Y/n" if default else "y/N"
    while True:
        answer = input(f"{prompt} ({hint}): ").strip().lower()
        if not answer:
            return default
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        say("Please answer y or n.")


def parse_selection(text, count):
    """Parse "1 3", "1,3", "2-4" or "all" into 0-based indices, None if invalid."""
    text = text.strip().lower()
    if text == "all":
        return list(range(count))
    indices = []
    for part in re.split(r"[\s,]+", text):
        if not part:
            continue
        match = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not match:
            return None
        start = int(match[1])
        end = int(match[2] or start)
        if not 1 <= start <= end <= count:
            return None
        indices += [i - 1 for i in range(start, end + 1) if i - 1 not in indices]
    return indices


def run(cmd, cwd=None, env=None, quiet=False):
    """Run a command, show it and return True if it succeeded."""
    if not quiet:
        say(f"> {' '.join(str(c) for c in cmd)}")
    kwargs = {"cwd": cwd, "env": env}
    if quiet:
        kwargs.update(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        return subprocess.run([str(c) for c in cmd], **kwargs).returncode == 0
    except FileNotFoundError as err:
        say(f"ERROR: Could not run {cmd[0]}: {err}")
        return False


def output(cmd, cwd=None, env=None):
    """Run a command and return its stripped output, or "" if it failed."""
    try:
        result = subprocess.run([str(c) for c in cmd], cwd=cwd, env=env,
                                capture_output=True, text=True)
    except FileNotFoundError:
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def normalize(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def read_version():
    path = SCRIPT_DIR / "version.txt"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("version="):
                return line.split("=", 1)[1].strip()
    return "unknown"


# --------------------------------------------------------------------------- #
# Local projects
# --------------------------------------------------------------------------- #

@dataclass
class Project:
    path: Path
    name: str  # Distribution name


def is_project(path):
    return (path / "pyproject.toml").is_file() or (path / "setup.py").is_file()


def project_name(path):
    """Read the distribution name of a project, falling back to the folder name."""
    pyproject = path / "pyproject.toml"
    if pyproject.is_file():
        text = pyproject.read_text(encoding="utf-8", errors="replace")
        try:
            import tomllib
            name = tomllib.loads(text).get("project", {}).get("name")
        except Exception:
            match = re.search(r'^\[project\][^\[]*?^name\s*=\s*["\']([^"\']+)', text, re.M | re.S)
            name = match[1] if match else None
        if name:
            return name
    setup_cfg = path / "setup.cfg"
    if setup_cfg.is_file():
        parser = configparser.ConfigParser(interpolation=None)
        try:
            parser.read(setup_cfg, encoding="utf-8")
            name = parser.get("metadata", "name", fallback=None)
        except configparser.Error:
            name = None
        if name:
            return name
    setup_py = path / "setup.py"
    if setup_py.is_file():
        text = setup_py.read_text(encoding="utf-8", errors="replace")
        match = re.search(r'\bname\s*=\s*["\']([\w.-]+)["\']', text)
        if match:
            return match[1]
    return path.name


def discover_projects(folders):
    """Find Python projects in the folders and their direct subfolders."""
    projects, seen = [], set()
    for folder in folders:
        candidates = [folder]
        try:
            candidates += sorted((p for p in folder.iterdir() if p.is_dir()),
                                 key=lambda p: p.name.lower())
        except OSError:
            continue
        for path in candidates:
            path = path.resolve()
            if path in seen or path == SCRIPT_DIR or path.name.startswith("."):
                continue
            seen.add(path)
            if is_project(path):
                projects.append(Project(path, project_name(path)))
    return projects


def default_project_folders():
    folders = []
    for folder in (Path.cwd(), SCRIPT_DIR.parent):
        folder = folder.resolve()
        if folder not in folders and folder != SCRIPT_DIR:
            folders.append(folder)
    return folders


# --------------------------------------------------------------------------- #
# Conda and environments
# --------------------------------------------------------------------------- #

def is_conda_root(path):
    python = path / ("python.exe" if IS_WINDOWS else "bin/python")
    return python.exists() and (path / "condabin").is_dir()


def find_conda_root():
    """Find the conda installation if the launcher did not pass it."""
    candidates = [Path(sys.prefix)]
    if os.environ.get("CONDA_EXE"):
        candidates.append(Path(os.environ["CONDA_EXE"]).parent.parent)
    environments = Path.home() / ".conda" / "environments.txt"
    if environments.is_file():
        candidates += [Path(line.strip()) for line in
                       environments.read_text(encoding="utf-8").splitlines() if line.strip()]
    for path in candidates:
        if is_conda_root(path):
            return path
    raise SetupError("Could not find your conda installation. "
                     "Start mne_setup.bat / mne_setup.sh or pass --conda-root.")


class Conda:
    def __init__(self, root):
        self.root = Path(root).resolve()
        if not is_conda_root(self.root):
            raise SetupError(f"{self.root} is not a conda installation.")
        exe = self.root / ("Scripts/conda.exe" if IS_WINDOWS else "bin/conda")
        if exe.exists():
            self.conda = [exe]
        else:
            python = self.root / ("python.exe" if IS_WINDOWS else "bin/python")
            self.conda = [python, "-m", "conda"]
        mamba = self.root / ("Scripts/mamba.exe" if IS_WINDOWS else "bin/mamba")
        self.mamba = [mamba] if mamba.exists() else None
        self._info = None

    def info(self):
        if self._info is None:
            text = output(self.conda + ["info", "--json"])
            if not text:
                raise SetupError(f"Could not run conda from {self.root}.")
            self._info = json.loads(text)
        return self._info

    def forget_envs(self):
        self._info = None

    def environments(self):
        """Prefixes of all environments except base."""
        root = Path(self.info()["root_prefix"]).resolve()
        envs = [Path(p).resolve() for p in self.info()["envs"]]
        return [p for p in envs if p != root]

    def find_env(self, name_or_path):
        """Return the prefix of an existing environment or None."""
        candidate = Path(name_or_path).expanduser()
        if (candidate / "conda-meta").is_dir():
            return candidate.resolve()
        envs = self.environments()
        for envs_dir in self.info().get("envs_dirs", []):
            prefix = (Path(envs_dir) / name_or_path).resolve()
            if prefix in envs:
                return prefix
        for prefix in envs:
            if prefix.name == name_or_path:
                return prefix
        return None

    def choose_solver(self):
        if self.mamba and ask_yes_no("mamba is available. Use mamba as solver?", True):
            return self.mamba
        return self.conda

    @staticmethod
    def run(solver, *args):
        """Run a conda/mamba command independent of the shell's active environment."""
        env = os.environ.copy()
        # conda refuses to remove the "current" environment, which is the one
        # activated in the shell that started the setup.
        for var in ("CONDA_PREFIX", "CONDA_DEFAULT_ENV", "CONDA_PROMPT_MODIFIER"):
            env.pop(var, None)
        return run(solver + list(args), env=env)


@dataclass
class DevPackage:
    name: str
    kind: str  # "editable" or "url"
    source: str  # Local path or pip VCS URL

    def describe(self):
        label = "local" if self.kind == "editable" else "GitHub"
        return f"{self.name:<24} {label:<7} {self.source}"


class Environment:
    """A conda environment, used without activating it."""

    def __init__(self, prefix, use_uv=True):
        self.prefix = Path(prefix)
        self.name = self.prefix.name
        self.python = self.prefix / ("python.exe" if IS_WINDOWS else "bin/python")
        if not self.python.exists():
            raise SetupError(f"No Python found in environment {self.prefix}.")
        self.env = self._activated_environ()
        self._uv = None if use_uv else False  # None: not checked yet
        self._metadata_checked = False

    def _activated_environ(self):
        """Environment variables equivalent to an activated environment."""
        env = os.environ.copy()
        if IS_WINDOWS:
            dirs = [self.prefix, self.prefix / "Library/mingw-w64/bin",
                    self.prefix / "Library/usr/bin", self.prefix / "Library/bin",
                    self.prefix / "Scripts", self.prefix / "bin"]
        else:
            dirs = [self.prefix / "bin"]
        env["PATH"] = os.pathsep.join([str(d) for d in dirs] + [env.get("PATH", "")])
        env["CONDA_PREFIX"] = str(self.prefix)
        env["CONDA_DEFAULT_ENV"] = self.name
        env.pop("PYTHONHOME", None)
        return env

    def python_run(self, args, cwd=None, quiet=False):
        return run([self.python] + list(args), cwd=cwd, env=self.env, quiet=quiet)

    def has_uv(self):
        """Make uv available in the environment, return False to use pip."""
        if self._uv is None:
            self._uv = self.python_run(["-c", "import uv"], quiet=True)
            if not self._uv:
                say("Installing uv into the environment for faster installations...")
                self._uv = self.pip_only("install", "uv")
                if not self._uv:
                    say("Warning: uv could not be installed, using pip instead.")
        return self._uv

    def pip_only(self, *args, cwd=None):
        """Run pip itself, never uv."""
        # Run outside the repositories by default, so that a local folder
        # (like "mne") is not mistaken for the requested package.
        return self.python_run(["-m", "pip", *args], cwd=cwd or tempfile.gettempdir())

    def site_packages(self):
        if IS_WINDOWS:
            return [self.prefix / "Lib" / "site-packages"]
        return sorted(self.prefix.glob("lib/python*/site-packages"))

    def remove_duplicate_conda_metadata(self):
        """Delete .egg-info entries that duplicate a conda package's .dist-info.

        Some conda-forge packages (like vtk-base) install both for the same
        version. uv then ignores the installed version ("multiple distributions
        found") and tries to replace it with a PyPI wheel, which fails because
        conda packages without a RECORD file cannot be uninstalled. Only
        metadata of the same version is deleted, never package code.
        """
        def key(path):
            name, _, rest = path.stem.partition("-")
            return normalize(name), rest.split("-")[0]

        for site in self.site_packages():
            conda_dists = {key(d) for d in site.glob("*.dist-info")
                           if (d / "INSTALLER").is_file()
                           and (d / "INSTALLER").read_text(encoding="utf-8").strip() == "conda"}
            for egg in site.glob("*.egg-info"):
                if key(egg) not in conda_dists:
                    continue
                say(f"Removing {egg.name}, a duplicate of the conda package's metadata "
                    "that keeps uv from recognizing the installed version...")
                try:
                    if egg.is_dir():
                        shutil.rmtree(egg)
                    else:
                        egg.unlink()
                except OSError as err:
                    say(f"Warning: could not remove {egg}: {err}")

    def installed_qt(self):
        """The Qt bindings (from QT_VARIANTS) installed in the environment."""
        names = {normalize(d.stem.partition("-")[0])
                 for site in self.site_packages() for d in site.glob("*.dist-info")}
        return [q for q in QT_VARIANTS if normalize(q) in names]

    def pip(self, *args, cwd=None, qt_guard=True):
        """Run a pip command, with uv ("uv pip ...") when it is available.

        With qt_guard, an installation adds no Qt binding to an environment
        that already has one: a package that requires another binding (like
        PyQt5 next to PySide6) uses the installed one through qtpy instead.
        Two bindings in one environment load two Qt versions into one process
        when different libraries import different bindings.
        """
        if not self._metadata_checked:
            self._metadata_checked = True
            self.remove_duplicate_conda_metadata()
        command, *rest = args
        qt_before = self.installed_qt() if command == "install" else []
        with tempfile.TemporaryDirectory() as tmp:
            if not self.has_uv():
                ok = self.pip_only(*args, cwd=cwd)
            else:
                if command == "uninstall":
                    rest = [a for a in rest if a != "-y"]  # uv does not ask
                if qt_guard and qt_before:
                    # uv's overrides replace every requirement of a package; with a
                    # marker that is never true, the package is never installed.
                    overrides = Path(tmp) / "qt-overrides.txt"
                    overrides.write_text("".join(f'{q} ; sys_platform == "never"\n'
                                                 for q in QT_VARIANTS if q not in qt_before),
                                         encoding="utf-8")
                    rest = ["--overrides", overrides, *rest]
                ok = self.python_run(["-m", "uv", "pip", command, "--python", self.python,
                                      *rest], cwd=cwd or tempfile.gettempdir())
        if qt_before:
            added = [q for q in self.installed_qt() if q not in qt_before]
            if added:
                say(f"Warning: {', '.join(added)} was installed next to "
                    f"{', '.join(qt_before)}. Libraries may now use different Qt bindings "
                    "(qtpy prefers PyQt5 unless QT_API is set). Uninstall the one you do "
                    "not want.")
        return ok

    def installed(self):
        """Return {normalized name: info} for the installed Python packages."""
        result = subprocess.run([self.python, str(Path(__file__).resolve()), "_inspect"],
                                env=self.env, capture_output=True, text=True)
        for line in result.stdout.splitlines():
            if line.startswith(INSPECT_MARKER):
                return json.loads(line[len(INSPECT_MARKER):])
        raise SetupError(f"Could not list the packages of {self.prefix}:\n{result.stderr}")

    def dev_packages(self, installed=None):
        """Packages installed from a local folder (editable) or from a VCS URL."""
        packages = []
        for info in (installed or self.installed()).values():
            direct = info["direct_url"]
            if not direct:
                continue
            if direct.get("dir_info", {}).get("editable"):
                packages.append(DevPackage(info["name"], "editable", str(url_to_path(direct["url"]))))
            elif "vcs_info" in direct:
                vcs = direct["vcs_info"]
                spec = f"{vcs.get('vcs', 'git')}+{direct['url']}"
                if vcs.get("requested_revision"):
                    spec += f"@{vcs['requested_revision']}"
                packages.append(DevPackage(info["name"], "url", spec))
        return sorted(packages, key=lambda p: normalize(p.name))

    def sys_info(self):
        heading("MNE system info")
        self.python_run(["-c", "import mne; mne.sys_info()"])


def url_to_path(url):
    from urllib.parse import unquote, urlparse
    from urllib.request import url2pathname

    parsed = urlparse(url)
    path = f"//{parsed.netloc}{parsed.path}" if parsed.netloc else parsed.path
    return Path(url2pathname(unquote(path)))


def inspect_installed():
    """Print the installed packages as JSON (run with the environment's Python)."""
    from importlib import metadata

    packages = {}
    for dist in metadata.distributions():
        name = dist.metadata["Name"]
        if not name or normalize(name) in packages:
            continue
        installer = (dist.read_text("INSTALLER") or "").strip().lower()
        direct = dist.read_text("direct_url.json")
        # conda packages may carry a direct_url.json from their build.
        direct = json.loads(direct) if direct and installer != "conda" else None
        packages[normalize(name)] = {"name": name, "version": dist.version,
                                     "installer": installer, "direct_url": direct}
    print(INSPECT_MARKER + json.dumps(packages))


def pip_url(url):
    """Turn a GitHub link into a pip VCS URL.

    https://github.com/owner/repo                -> git+https://github.com/owner/repo
    https://github.com/owner/repo/tree/<branch>  -> git+https://github.com/owner/repo.git@<branch>
    https://github.com/owner/repo/commit/<sha>   -> git+https://github.com/owner/repo.git@<sha>
    https://github.com/owner/repo/pull/<number>  -> ...repo.git@refs/pull/<number>/head
    URLs that already start with git+ are kept.
    """
    url = url.strip().rstrip("/")
    if url.startswith("git+"):
        return url
    match = re.match(r"(https?://[^/]+/[^/]+/[^/]+?)(?:\.git)?/(tree|commit|pull)/(.+)$", url)
    if match:
        base, kind, ref = match.groups()
        if kind == "pull":
            ref = f"refs/pull/{ref.split('/')[0]}/head"
        return f"git+{base}.git@{ref}"
    return f"git+{url}"


def dist_name_from_url(spec):
    """Guess the distribution name from the repository name of a pip VCS URL."""
    from urllib.parse import urlparse

    path = urlparse(spec.split("+", 1)[-1]).path.split("@")[0].rstrip("/")
    repo = re.sub(r"\.git$", "", path.rsplit("/", 1)[-1])
    return REPO_TO_DIST.get(repo, repo)


@dataclass
class EnvironmentSpec:
    """The contents of a conda environment file (environment.yml)."""
    channels: list
    conda: list  # conda package specs
    pip: list  # pip requirements

    @classmethod
    def parse(cls, text):
        try:
            from ruamel.yaml import YAML  # a dependency of conda itself
        except ImportError:
            raise SetupError("Reading environment.yml needs ruamel.yaml, which comes with "
                             "conda. Run the setup with the Python of your conda "
                             "installation.") from None
        try:
            data = YAML(typ="safe").load(text) or {}
        except Exception as err:
            raise SetupError(f"Could not read environment.yml: {err}") from None
        conda, pip = [], []
        for dep in data.get("dependencies") or []:
            if isinstance(dep, dict):
                pip += [str(req) for req in dep.get("pip") or []]
            else:
                conda.append(str(dep))
        channels = [str(c) for c in data.get("channels") or [] if c != "nodefaults"]
        return cls(channels or ["conda-forge"], conda, pip)

    def set_python(self, version):
        """Require the given Python version instead of the file's."""
        is_python = [re.fullmatch(r"python(\s*[<>=!~].*)?", spec.strip()) is not None
                     for spec in self.conda]
        self.conda = [s for s, py in zip(self.conda, is_python) if not py]
        self.conda.insert(0, f"python={version}")


# --------------------------------------------------------------------------- #
# Installation steps
# --------------------------------------------------------------------------- #

def split_extras_and_groups(path, name, wanted):
    """Split the wanted names into extras and dependency groups of the project."""
    pyproject = Path(path) / "pyproject.toml"
    if not pyproject.is_file():
        return wanted, []
    if tomllib is None:
        say("Warning: dependency groups need Python 3.11 or newer to run the setup; "
            f"installing {', '.join(wanted)} as extras.")
        return wanted, []
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        say(f"Warning: could not read {pyproject} ({err}); "
            f"installing {', '.join(wanted)} as extras.")
        return wanted, []
    project = data.get("project", {})
    groups_defined = {normalize(g) for g in data.get("dependency-groups", {})}
    groups = [w for w in wanted if normalize(w) in groups_defined]
    if not project or "optional-dependencies" in project.get("dynamic", []):
        # The extras are not listed in pyproject.toml: try the rest as extras.
        return [w for w in wanted if w not in groups], groups
    extras_defined = {normalize(e) for e in project.get("optional-dependencies", {})}
    extras = [w for w in wanted if normalize(w) in extras_defined]
    groups = [w for w in groups if w not in extras]
    unknown = [w for w in wanted if w not in extras and w not in groups]
    if unknown:
        say(f"Note: {name} has no extra or dependency group named {', '.join(unknown)}, "
            "skipping it.")
    return extras, groups


def editable_install_args(path, name):
    """pip arguments for an editable installation with the configured extras and groups."""
    wanted = [w for w in EXTRAS.get(normalize(name), "").split(",") if w]
    extras, groups = split_extras_and_groups(path, name, wanted) if wanted else ([], [])
    args = ["install", "-e", f".[{','.join(extras)}]" if extras else "."]
    for group in groups:
        args += ["--group", group]
    return args


def install_editable(env, path, name):
    key = normalize(name)
    say(f"Installing {name} in editable mode from {path}...")
    if key in UNINSTALL_FIRST:
        env.pip("uninstall", "-y", name)
    if not env.pip(*editable_install_args(path, name), cwd=path):
        return False
    if key in PRE_COMMIT:
        say(f"Installing pre-commit hooks for {name}...")
        env.pip("install", "pre-commit")
        env.python_run(["-m", "pre_commit", "install", "--install-hooks"], cwd=path)
    return True


def install_from_url(env, spec, name, installed):
    say(f"Installing {name or spec} from {spec}...")
    if name and normalize(name) in installed and not env.pip("uninstall", "-y", name):
        return False
    return env.pip("install", f"{name} @ {spec}" if name else spec)


def install_qt(env):
    say("Which Qt binding do you want to install?")
    for i, variant in enumerate(QT_VARIANTS, 1):
        say(f"  {i}) {variant}")
    say("  0) none")
    choice = ask("Qt binding", "1")
    if choice == "0":
        return True
    if choice not in [str(i) for i in range(1, len(QT_VARIANTS) + 1)]:
        say("Invalid choice, using PySide6.")
        choice = "1"
    variant = QT_VARIANTS[int(choice) - 1]
    version = ask("Specific Qt version (leave empty for the latest)")
    return env.pip("install", f"{variant}=={version}" if version else variant, qt_guard=False)


def git(path, *args, quiet=False):
    return run(["git", *args], cwd=path, quiet=quiet)


def git_output(path, *args):
    return output(["git", *args], cwd=path)


def update_repository(name, path, failed):
    """Fetch the remotes and merge the default branch into the current branch."""
    if not git_output(path, "rev-parse", "--is-inside-work-tree"):
        say(f"Warning: {path} is not a git repository, skipping git update...")
        return
    remotes = git_output(path, "remote").split()
    remote = "upstream" if "upstream" in remotes else "origin" if "origin" in remotes else None
    if remote is None:
        say("Warning: Neither 'upstream' nor 'origin' remote found, skipping git update...")
        return

    say("Fetching all remotes...")
    if not git(path, "fetch", "--all", "--prune"):
        failed.append(f"{name} (fetch)")

    head = f"refs/remotes/{remote}/HEAD"
    ref = git_output(path, "symbolic-ref", "--quiet", "--short", head)
    if not ref:
        git(path, "remote", "set-head", remote, "--auto", quiet=True)
        ref = git_output(path, "symbolic-ref", "--quiet", "--short", head)
    if not ref:
        for branch in ("main", "master"):
            if git(path, "show-ref", "--verify", "--quiet",
                   f"refs/remotes/{remote}/{branch}", quiet=True):
                ref = f"{remote}/{branch}"
                break
    if not ref:
        say(f"Warning: Could not determine the default branch of '{remote}', skipping merge...")
        failed.append(f"{name} (default branch)")
        return

    current = git_output(path, "branch", "--show-current")
    if not current:
        say("Warning: Repository is in detached HEAD state, skipping merge...")
        failed.append(f"{name} (detached HEAD)")
        return

    say(f"Merging {ref} into {current}...")
    if not git(path, "merge", "--no-edit", "--autostash", ref):
        say(f"Warning: Merge of {ref} into {current} failed, aborting merge...")
        git(path, "merge", "--abort", quiet=True)
        failed.append(f"{name} (merge)")


def valid_version(version):
    try:
        from pip._vendor.packaging.version import InvalidVersion, Version
    except ImportError:
        return True
    try:
        Version(version)
    except InvalidVersion:
        return False
    return True


def conda_constraints(installed):
    """pip constraints that keep the conda-installed packages at their versions."""
    return [f"{info['name']}=={info['version']}" for info in installed.values()
            if info["installer"] == "conda" and valid_version(info["version"])]


def conda_packages_providing(env, name):
    """The conda packages in the environment that install the given distribution.

    conda-forge splits some packages into NAME (all dependencies) and NAME-base
    (the package itself), like mne and mne-base.
    """
    meta = env.prefix / "conda-meta"
    key = normalize(name)
    return [c for c in (key, f"{key}-base") if any(meta.glob(f"{c}-[0-9]*.json"))]


def upgrade_pip_packages(env):
    """Upgrade pip-installed packages to the newest mutually compatible versions.

    conda-installed packages and packages installed from a URL keep their
    version (as constraints); editable installations are reinstalled so that
    their requirements are respected.
    """
    upgrade, editables, constraints, kept = [], [], [], []
    for info in env.installed().values():
        direct = info["direct_url"]
        if direct and direct.get("dir_info", {}).get("editable"):
            editables.append(url_to_path(direct["url"]))
            continue
        if direct:
            kept.append(info["name"])
        elif info["installer"] in ("pip", "uv"):
            # uv cannot replace itself while it runs (on Windows), see below.
            if normalize(info["name"]) != "uv":
                upgrade.append(info["name"])
            continue
        if valid_version(info["version"]):
            constraints.append(f"{info['name']}=={info['version']}")

    if kept:
        say("Keeping packages installed from a URL: " + ", ".join(sorted(kept)))
    if env.has_uv():
        say("Upgrading uv...")
        env.pip_only("install", "--upgrade", "uv")
    if not upgrade and not editables:
        say("No pip-installed packages found.")
        return True
    say(f"Upgrading {len(upgrade)} pip-installed packages and the requirements "
        f"of {len(editables)} editable installations...")
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "constraints.txt").write_text("\n".join(constraints) + "\n", encoding="utf-8")
        (tmp / "upgrade.txt").write_text("\n".join(sorted(upgrade)) + "\n", encoding="utf-8")
        args = ["install", "--upgrade", "-c", tmp / "constraints.txt", "-r", tmp / "upgrade.txt"]
        for path in editables:
            args += ["-e", path]
        return env.pip(*args, cwd=tmp)


def report(failed, success_message):
    say()
    if failed:
        say("Finished with problems in:")
        for item in failed:
            say(f"  - {item}")
    else:
        say(success_message)


# --------------------------------------------------------------------------- #
# Actions
# --------------------------------------------------------------------------- #

class Setup:
    def __init__(self, conda, project_folders, use_uv=True):
        self.use_uv = use_uv
        self.conda = conda
        self.project_folders = project_folders
        self.projects = discover_projects(project_folders)
        self.env = None
        self.qt_asked = set()  # Environments for which the Qt binding was chosen

    # Environment selection ---------------------------------------------------

    def use_environment(self, prefix):
        self.env = Environment(prefix, self.use_uv)
        say(f"Environment: {self.env.name} ({self.env.prefix})")

    def select_environment(self, requested=None):
        if requested is None:
            envs = self.conda.environments()
            heading("Select an environment")
            for i, prefix in enumerate(envs, 1):
                say(f"  {i}) {prefix.name:<20} {prefix}")
            default = self.env.name if self.env else os.environ.get("CONDA_DEFAULT_ENV", "")
            if not default or default == "base":
                default = DEFAULT_DEV_ENV
            requested = ask("Environment (number, name or path)", default)
            if requested.isdigit() and 1 <= int(requested) <= len(envs):
                requested = str(envs[int(requested) - 1])
        prefix = self.conda.find_env(requested)
        if prefix is None:
            raise SetupError(f"Conda environment '{requested}' not found.")
        if prefix == Path(self.conda.info()["root_prefix"]).resolve():
            raise SetupError("Refusing to change the conda base environment.")
        self.use_environment(prefix)
        self.show_dev_packages()

    def require_environment(self, requested=None):
        if requested is not None or self.env is None:
            self.select_environment(requested)
        return self.env

    def show_dev_packages(self, packages=None):
        packages = self.env.dev_packages() if packages is None else packages
        if not packages:
            say("No development packages installed (no local or GitHub installations).")
            return
        say("Development packages:")
        for i, pkg in enumerate(packages, 1):
            say(f"  {i}) {pkg.describe()}")

    # Environment creation ----------------------------------------------------

    def mne_environment_yml(self):
        """Return the text of mne-python's environment.yml."""
        try:
            with urllib.request.urlopen(ENVIRONMENT_YML_URL, timeout=30) as response:
                text = response.read().decode("utf-8")
            say(f"Using {ENVIRONMENT_YML_URL}")
            return text
        except (OSError, ValueError) as err:
            error = err
        local = next((p.path / "environment.yml" for p in self.projects
                      if normalize(p.name) == "mne" and (p.path / "environment.yml").is_file()),
                     None)
        if local is None:
            raise SetupError(f"Could not download {ENVIRONMENT_YML_URL} ({error}), and no "
                             "local mne-python repository with an environment.yml was found.")
        say(f"Could not download {ENVIRONMENT_YML_URL} ({error}), using {local}")
        return local.read_text(encoding="utf-8")

    def dev_environment_spec(self, python_version=""):
        """Read mne-python's environment.yml, with the Python version if one is given.

        Without a version, conda chooses the newest Python that all of MNE's
        dependencies support.
        """
        spec = EnvironmentSpec.parse(self.mne_environment_yml())
        if python_version:
            spec.set_python(python_version)
        return spec

    def create_from_spec(self, solver, location, spec):
        """Create a conda environment with the conda packages of an environment file.

        location is ["-n", name] or ["-p", prefix]. "conda env create" is not
        used: it always adds the configured channels (like "defaults", which
        needs its terms of service accepted), while the MNE installation guide
        uses only conda-forge with strict channel priority.
        """
        with tempfile.TemporaryDirectory() as tmp:
            spec_file = Path(tmp) / "conda-packages.txt"
            spec_file.write_text("\n".join(spec.conda) + "\n", encoding="utf-8")
            channels = [f"--channel={channel}" for channel in spec.channels]
            return self.conda.run(solver, "create", "-y", "--override-channels",
                                  "--strict-channel-priority", *channels, *location,
                                  "--file", spec_file)

    def install_pip_part(self, spec):
        """Install the pip packages of an environment file.

        The conda packages keep their versions (as constraints), so pip never
        replaces them. If the requirements do not fit together, each one is
        installed on its own. Returns the requirements that failed.
        """
        if not spec.pip:
            return []
        say("Installing the pip packages of environment.yml...")
        env = self.env
        with tempfile.TemporaryDirectory() as tmp:
            constraints = Path(tmp) / "conda-constraints.txt"
            constraints.write_text("\n".join(conda_constraints(env.installed())) + "\n",
                                   encoding="utf-8")
            requirements = Path(tmp) / "requirements.txt"
            requirements.write_text("\n".join(spec.pip) + "\n", encoding="utf-8")
            if env.pip("install", "-c", constraints, "-r", requirements, cwd=tmp):
                return []
            say("The pip packages do not fit together with the conda packages; "
                "installing them one by one...")
            return [req for req in spec.pip
                    if not env.pip("install", "-c", constraints, req, cwd=tmp)]

    def remove_conda_copy(self, name):
        """Remove the conda installation of a package that is installed in editable mode.

        Like "conda remove --force mne-base" in the MNE contributor guide: only
        the package itself is removed, its dependencies stay. Otherwise conda's
        records would still list it, and a later conda command could install it
        again over the editable installation and hide it.
        """
        names = conda_packages_providing(self.env, name)
        if not names:
            return True
        say(f"Removing {', '.join(names)} installed by conda, "
            "which the editable installation replaces...")
        return self.conda.run(self.conda.conda, "remove", "--force", "-y",
                              "-p", self.env.prefix, "--override-channels",
                              "--channel=conda-forge", *names)

    def install_dev_package(self, path, name):
        """Install a local repository in editable mode, return False if that failed."""
        if not self.remove_conda_copy(name):
            say(f"Warning: could not remove the conda installation of {name}.")
        return install_editable(self.env, path, name)

    def install_qt_and_ipython(self, qt=None, ipython=True):
        """Install a Qt binding and IPython unless the environment has them.

        qt: the Qt bindings to install, or None to offer a choice when none is installed.
        Returns the names of the packages that failed.
        """
        env = self.env
        installed = env.installed()
        failed = []
        if qt is None:
            if not any(normalize(q) in installed for q in QT_VARIANTS) and not install_qt(env):
                failed.append("Qt")
        for name in qt or []:
            if normalize(name) not in installed:
                say(f"Installing {name}...")
                if not env.pip("install", name, qt_guard=False):
                    failed.append(name)
        self.qt_asked.add(env.prefix)
        if ipython and "ipython" not in installed:
            say("Installing IPython...")
            if not env.pip("install", "ipython"):
                failed.append("ipython")
        return failed

    # Actions -----------------------------------------------------------------

    def create(self, requested=None):
        heading("Create a new environment")
        conda = self.conda
        solver = conda.choose_solver()
        dev = ask_yes_no("Create a development environment? (n: normal installation of MNE)", True)
        name = requested or ask("Environment name", DEFAULT_DEV_ENV if dev else "mne")

        existing = conda.find_env(name)
        if existing and not ask_yes_no(f"Environment '{name}' already exists at {existing}. "
                                       "Remove it and create it again?", False):
            say("Environment creation cancelled.")
            return

        if dev:
            say("The environment is created from mne-python's environment.yml, "
                "as in the MNE contributor guide.")
            python_version = ask("Specific Python version "
                                 "(leave empty for the newest one MNE supports)")
            env_spec = self.dev_environment_spec(python_version)
        else:
            mne_version = ask("Specific MNE version (leave empty for the latest)")
            core = ask_yes_no("Install only the core dependencies (mne-base)?", False)
            mne = "mne-base" if core else "mne"
            if mne_version:
                mne += f"={mne_version}"

        if existing and not conda.run(solver, "env", "remove", "-p", existing, "-y"):
            raise SetupError(f"Could not remove environment '{name}'.")
        if dev:
            ok = self.create_from_spec(solver, ["-n", name], env_spec)
        else:
            ok = conda.run(solver, "create", "-y", "--strict-channel-priority",
                           "--channel=conda-forge", "-n", name, "pip", mne)
        conda.forget_envs()
        if not ok:
            raise SetupError(f"Could not create environment '{name}'.")
        say(f"Environment '{name}' has been created.")
        self.use_environment(conda.find_env(name))

        if dev:
            pip_failed = self.install_pip_part(env_spec)
            if pip_failed:
                say("Warning: these pip packages of environment.yml do not fit the conda "
                    f"packages and were skipped: {', '.join(pip_failed)}")
            self.install_qt_and_ipython()
            self.add(interactive=True)
        else:
            self.env.sys_info()

    def reinstall(self, requested=None, interactive=True):
        env = self.require_environment(requested)
        heading(f"Reinstall {env.name}")

        # Collect what to restore before the environment is deleted.
        installed = env.installed()
        packages = env.dev_packages(installed)
        qt_keys = {normalize(q) for q in QT_VARIANTS}
        qt = [info["name"] for key, info in installed.items() if key in qt_keys]
        ipython = "ipython" in installed
        meta = env.prefix / "conda-meta"
        conda_mne = next((m for m in ("mne-base", "mne") if any(meta.glob(f"{m}-[0-9]*.json"))),
                         None)
        current_python = output([env.python, "-c",
                                 "import sys; print('%d.%d' % sys.version_info[:2])"])

        say(f"{env.prefix} will be deleted and created again with:")
        say(f"  Python (currently {current_python or 'unknown'})")
        if conda_mne:
            say(f"  {conda_mne} from conda-forge")
        else:
            say("  the packages of mne-python's environment.yml (MNE contributor guide)")
        if qt:
            say(f"  Qt binding: {', '.join(qt)} (newest version)")
        if ipython:
            say("  IPython")
        for pkg in packages:
            missing = pkg.kind == "editable" and not Path(pkg.source).is_dir()
            say(f"  {pkg.describe()}{'  (FOLDER NOT FOUND, will be skipped)' if missing else ''}")
        say("Other packages are only installed again if they are requirements of these.")
        python_version = ask("Python version ('auto': the newest one MNE supports)", "auto")
        if python_version == "auto":
            python_version = ""
        if not ask_yes_no(f"Delete and recreate {env.name} now?", False):
            say("Reinstallation cancelled.")
            return

        env_spec = None if conda_mne else self.dev_environment_spec(python_version)
        solver = self.conda.choose_solver()
        prefix = env.prefix
        if not self.conda.run(solver, "env", "remove", "-p", prefix, "-y"):
            raise SetupError(f"Could not remove {prefix}. Close programs that use it and "
                             "try again.")
        if conda_mne:
            python = [f"python={python_version}"] if python_version else []
            ok = self.conda.run(solver, "create", "-y", "--strict-channel-priority",
                                "--channel=conda-forge", "-p", prefix, *python, "pip", conda_mne)
        else:
            ok = self.create_from_spec(solver, ["-p", prefix], env_spec)
        self.conda.forget_envs()
        if not ok:
            raise SetupError(f"Could not create {prefix} again.")
        self.use_environment(prefix)
        env = self.env

        failed = []
        if env_spec:
            failed += [f"{req} (from environment.yml, does not fit the conda packages)"
                       for req in self.install_pip_part(env_spec)]
        failed += self.install_qt_and_ipython(qt, ipython)
        for pkg in packages:
            heading(pkg.name)
            if pkg.kind == "url":
                if not install_from_url(env, pkg.source, pkg.name, {}):
                    failed.append(f"{pkg.name} (install from GitHub)")
            elif not Path(pkg.source).is_dir():
                failed.append(f"{pkg.name} (folder not found: {pkg.source})")
            elif not self.install_dev_package(Path(pkg.source), pkg.name):
                failed.append(f"{pkg.name} (pip install)")
        report(failed, f"{env.name} has been reinstalled successfully!")
        env.sys_info()

    def add(self, requested=None, interactive=True):
        env = self.require_environment(requested)
        heading(f"Add development packages to {env.name}")
        installed = env.installed()
        editable_paths = {Path(p.source).resolve() for p in env.dev_packages(installed)
                          if p.kind == "editable"}
        folders = ", ".join(str(f) for f in self.project_folders)
        say(f"Python projects in {folders}:")
        for i, project in enumerate(self.projects, 1):
            mark = "  [installed]" if project.path in editable_paths else ""
            say(f"  {i:>2}) {project.name:<28} {project.path}{mark}")
        say("   g) a version from GitHub (or another git URL)")
        say("   p) another local folder")
        choice = ask("Packages to add (e.g. 1 3 5-7, g, p; empty to cancel)")
        if not choice:
            return

        failed = []
        tokens = re.split(r"[\s,]+", choice.lower())
        numbers = " ".join(t for t in tokens if t not in ("g", "p"))
        indices = parse_selection(numbers, len(self.projects)) if numbers else []
        if indices is None:
            raise SetupError(f"Invalid selection: {choice}")

        if env.prefix not in self.qt_asked and not any(normalize(q) in installed
                                                        for q in QT_VARIANTS):
            self.qt_asked.add(env.prefix)
            if ask_yes_no("No Qt binding is installed. Install one now?", True):
                if not install_qt(env):
                    failed.append("Qt")

        for i in indices:
            project = self.projects[i]
            heading(project.name)
            if not self.install_dev_package(project.path, project.name):
                failed.append(f"{project.name} (pip install)")
        if "p" in tokens:
            path = Path(ask("Path of the local repository")).expanduser().resolve()
            if not is_project(path):
                failed.append(f"{path} (no pyproject.toml or setup.py)")
            else:
                name = project_name(path)
                heading(name)
                if not self.install_dev_package(path, name):
                    failed.append(f"{name} (pip install)")
        if "g" in tokens:
            url = ask("GitHub link (e.g. https://github.com/mne-tools/mne-python/tree/main)")
            if url:
                spec = pip_url(url)
                name = dist_name_from_url(spec)
                heading(name or spec)
                if not install_from_url(env, spec, name, installed):
                    failed.append(f"{name or spec} (install from GitHub)")
        report(failed, "Packages added successfully!")

    def update(self, requested=None, interactive=True):
        env = self.require_environment(requested)
        heading(f"Update development packages in {env.name}")
        installed = env.installed()
        packages = env.dev_packages(installed)
        if not packages:
            say("No development packages installed, nothing to update.")
            return
        self.show_dev_packages(packages)
        if interactive:
            choice = ask("Packages to update (e.g. 1 3 5-7)", "all")
            indices = parse_selection(choice, len(packages))
            if indices is None:
                raise SetupError(f"Invalid selection: {choice}")
            packages = [packages[i] for i in indices]

        failed = []
        for pkg in packages:
            heading(pkg.name)
            if pkg.kind == "url":
                if not install_from_url(env, pkg.source, pkg.name, installed):
                    failed.append(f"{pkg.name} (install from GitHub)")
                continue
            path = Path(pkg.source)
            if not path.is_dir():
                say(f"Warning: {path} does not exist anymore, skipping...")
                failed.append(f"{pkg.name} (folder not found)")
                continue
            update_repository(pkg.name, path, failed)
            say(f"Renewing the editable installation of {pkg.name}...")
            if not self.remove_conda_copy(pkg.name):
                say(f"Warning: could not remove the conda installation of {pkg.name}.")
            if not env.pip(*editable_install_args(path, pkg.name), cwd=path):
                failed.append(f"{pkg.name} (pip install)")
        report(failed, "Packages updated successfully!")
        env.sys_info()

    def remove(self, requested=None, interactive=True):
        env = self.require_environment(requested)
        heading(f"Remove development packages from {env.name}")
        packages = env.dev_packages()
        if not packages:
            say("No development packages installed, nothing to remove.")
            return
        self.show_dev_packages(packages)
        choice = ask("Packages to remove (e.g. 1 3 5-7, all; empty to cancel)")
        if not choice:
            return
        indices = parse_selection(choice, len(packages))
        if indices is None:
            raise SetupError(f"Invalid selection: {choice}")
        stable = ask_yes_no("Install the stable versions from PyPI instead?", True)

        failed = []
        for i in indices:
            pkg = packages[i]
            heading(pkg.name)
            if not env.pip("uninstall", "-y", pkg.name):
                failed.append(f"{pkg.name} (uninstall)")
            elif stable and not env.pip("install", pkg.name):
                failed.append(f"{pkg.name} (stable install)")
        report(failed, "Packages removed successfully!")

    def refresh(self, requested=None, interactive=True):
        env = self.require_environment(requested)
        heading(f"Refresh {env.name} to the newest compatible versions")
        failed = []
        if ask_yes_no("Update the conda packages (conda update --all)?", True):
            solver = self.conda.choose_solver()
            if not self.conda.run(solver, "update", "--all", "-y", "-p", env.prefix):
                failed.append("conda update")
        if not upgrade_pip_packages(env):
            say("pip could not find a compatible set of newer versions.")
            failed.append("pip upgrade")
        heading("Checking package compatibility")
        if not env.pip("check"):
            failed.append("pip check (see the conflicts above)")
        report(failed, "Environment refreshed successfully!")
        env.sys_info()

    def info(self, requested=None, interactive=True):
        self.require_environment(requested).sys_info()

    def delete(self, requested=None, interactive=True):
        """Delete several environments in one go (conda removes only one at a time)."""
        heading("Delete environments")
        envs = self.conda.environments()
        if not envs:
            say("No environments found (the conda base environment is never deleted).")
            return
        active = Path(os.environ["CONDA_PREFIX"]).resolve() \
            if os.environ.get("CONDA_PREFIX") else None
        for i, prefix in enumerate(envs, 1):
            mark = "  (active in your terminal)" if prefix == active else ""
            say(f"  {i:>2}) {prefix.name:<20} {prefix}{mark}")
        default = ""
        if requested:
            prefix = self.conda.find_env(requested)
            if prefix not in envs:
                raise SetupError(f"Conda environment '{requested}' is not in the list above "
                                 "(the base environment is never deleted).")
            default = str(envs.index(prefix) + 1)
        choice = ask("Environments to delete (e.g. 1 3 5-7, all; empty to cancel)", default)
        if not choice:
            return
        indices = parse_selection(choice, len(envs))
        if not indices:
            raise SetupError(f"Invalid selection: {choice}")
        selected = [envs[i] for i in indices]
        say("These environments will be deleted:")
        for prefix in selected:
            say(f"  {prefix.name:<20} {prefix}")
        if not ask_yes_no(f"Delete {len(selected)} environment(s)?", False):
            say("Nothing deleted.")
            return

        failed = []
        for prefix in selected:
            say(f"Deleting {prefix}...")
            if not self.conda.run(self.conda.conda, "env", "remove", "-p", prefix, "-y"):
                failed.append(f"{prefix.name} (close programs that use it and try again)")
            elif self.env and self.env.prefix == prefix:
                self.env = None
        self.conda.forget_envs()
        report(failed, f"{len(selected)} environment(s) deleted.")

    # Menu --------------------------------------------------------------------

    def menu(self):
        say(f"MNE development setup {read_version()}")
        say(f"conda:    {self.conda.root}")
        say(f"installer: {'uv (pip as fallback)' if self.use_uv else 'pip'}")
        say(f"projects: {', '.join(str(f) for f in self.project_folders)} "
            f"({len(self.projects)} Python projects found)")
        default = os.environ.get("CONDA_DEFAULT_ENV", "")
        if default and default != "base" and self.conda.find_env(default):
            self.use_environment(self.conda.find_env(default))
        items = [
            ("Select an environment", self.select_environment),
            ("Create a new environment", self.create),
            ("Reinstall an environment (recreate it with the same packages)", self.reinstall),
            ("Delete environments (several at once)", self.delete),
            ("Add development packages (local repositories or GitHub)", self.add),
            ("Update development packages", self.update),
            ("Remove development packages (back to the stable PyPI version)", self.remove),
            ("Refresh to the newest compatible package versions", self.refresh),
            ("Show the MNE system info", self.info),
        ]
        while True:
            say()
            say(f"Environment: {self.env.name if self.env else '(none selected)'}")
            for i, (label, _) in enumerate(items, 1):
                say(f"  {i}) {label}")
            say("  0) Quit")
            choice = ask("Choose an option", "0")
            if choice == "0":
                return
            if not choice.isdigit() or not 1 <= int(choice) <= len(items):
                say("Invalid choice.")
                continue
            try:
                items[int(choice) - 1][1]()
            except SetupError as err:
                say(f"ERROR: {err}")
            except KeyboardInterrupt:
                say("\nCancelled.")


ACTIONS = ["create", "reinstall", "delete", "add", "update", "remove", "refresh", "info"]


def main(argv):
    if argv == ["_inspect"]:
        inspect_installed()
        return 0
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", nargs="?", choices=ACTIONS,
                        help="action to run; without one, a menu is shown")
    parser.add_argument("env", nargs="?", help="environment name or path")
    parser.add_argument("--conda-root", type=Path, help="conda installation to use")
    parser.add_argument("--no-uv", action="store_true",
                        help="install with pip instead of uv")
    parser.add_argument("--projects", type=Path, action="append",
                        help="folder with local repositories (can be given several times)")
    args = parser.parse_args(argv)
    try:
        conda = Conda(args.conda_root or find_conda_root())
        folders = [p.expanduser().resolve() for p in args.projects] if args.projects \
            else default_project_folders()
        setup = Setup(conda, folders, use_uv=not args.no_uv)
        if args.action is None:
            setup.menu()
        elif args.action == "create":
            setup.create(args.env)
        else:
            # Without the menu, "update" updates all development packages.
            getattr(setup, args.action)(args.env, interactive=False)
    except SetupError as err:
        say(f"ERROR: {err}")
        return 1
    except (KeyboardInterrupt, EOFError):
        say("\nCancelled.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
