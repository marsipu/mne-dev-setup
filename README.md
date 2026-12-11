# MNE Development Setup

One script to create and maintain conda environments for MNE development on Windows, Linux and macOS. No configuration file is needed.

- **conda is found automatically.**
- **Your repositories are found automatically.** Every Python project (with `pyproject.toml` or `setup.py`) is listed from two places: the folder you start the setup from, and the folder that contains `mne-dev-setup`. Each place's subfolders are included. You choose which ones to install.
- **The environment remembers what you develop.** pip records each editable or GitHub installation, so updating and removing work from the environment itself.

The setup is written in Python (`mne_setup.py`). It runs with the Python of your conda installation, so nothing else needs to be installed. Environments are never activated: the script calls conda and each environment's own Python directly. This lets one run create an environment and install into it.

## Usage

> **Note:** On a first-time conda installation, create any environment once with `conda create -n <env-name>` to accept the terms of service.

Put `mne-dev-setup` next to your repositories, for example:

```text
Code/
├── mne-dev-setup/
├── mne-python/
├── mne-qt-browser/
└── mne-bids/
```

Start the setup:

- Windows: double-click `mne_setup.bat`, or run it in a terminal.
- Linux/macOS: run `bash mne_setup.sh` in a terminal. On Linux you can also make it executable (`chmod +x mne_setup.sh`) and choose **Run in Terminal** in your file manager.

To use repositories in another folder, start the launcher from that folder (for example `..\mne-dev-setup\mne_setup.bat`) or pass `--projects <folder>`.

The menu offers:

1. **Select an environment.** Enter its number, name or full path. If an environment is already active, it is selected at the start. The conda base environment is never changed.
2. **Create a new environment.**
   - Development environment (default name `mnedev`): created from mne-python's [`environment.yml`](https://github.com/mne-tools/mne-python/blob/main/environment.yml), as described in the [MNE contributor guide](https://mne.tools/dev/development/contributing.html). The file is downloaded from the `main` branch. If the download fails, the file from your local mne-python repository is used. Its conda packages are installed only from conda-forge with strict channel priority, like the normal installation, so the `defaults` channels and their terms of service are not involved. Its pip packages are installed afterwards, with the conda packages kept at their versions so that pip never replaces them; a pip package that does not fit them is skipped and reported. conda chooses the newest Python that all of MNE's dependencies support, unless you enter a version. The file already includes PySide6 and IPython, so the Qt question is skipped. You then go straight on to adding packages.
   - Normal environment with MNE from conda-forge, as described in the [MNE installation guide](https://mne.tools/stable/install/manual_install.html) (optional version, optionally only the core dependencies via `mne-base`).
   - If the environment already exists, you are asked before it is removed.
3. **Reinstall an environment.** Deletes and recreates it with the same packages:
   - the Python version that conda chooses (`auto`, the default), or a version you enter
   - MNE from conda-forge (for normal environments), or the packages of mne-python's `environment.yml` (for development environments)
   - the Qt binding and IPython
   - all local and GitHub development packages

   You see the list and confirm before anything is deleted. Other packages are only installed again if they are requirements of these. This also works for the environment that is active in your terminal.
4. **Delete environments.** Choose several at once, for example `1 3 5-7` or `all`, and confirm the list. conda itself removes only one environment per command. The conda base environment is never listed.
5. **Add development packages.** Choose from the repositories found, for example `1 3 5-7`:
   - repositories are installed with `pip install -e`. If conda installed the package before (for example `mne-base`, which comes with conda's `mne-qt-browser`), it is first removed with `conda remove --force`, as in the MNE contributor guide. Only the package itself is removed, its dependencies stay, and conda can no longer install it again over your editable installation;
   - `g` installs a version from GitHub;
   - `p` installs a repository from any other folder.
   If no Qt binding is installed yet, you are offered one.
6. **Update development packages** (all, or the ones you choose):
   - Local repositories: `git fetch --all`, then merge the default branch of `upstream` (or `origin`) into the current branch, and reinstall in editable mode. Uncommitted changes are stashed and restored (`--autostash`). A merge with conflicts is aborted and reported.
   - GitHub installations: reinstalled from the same link, so they get the newest commit of the branch.
7. **Remove development packages.** Uninstalls the ones you choose and, if you want, installs the stable version from PyPI instead.
8. **Refresh** to the newest compatible package versions:
   - `conda update --all` for the conda packages (optional)
   - all pip- and uv-installed packages are upgraded in one run, so their versions fit each other. conda packages and GitHub installations keep their versions as constraints, and editable installations are reinstalled so their requirements are respected.
   - `pip check` reports remaining conflicts
9. **Show the MNE system info.**

At the end, each action lists the packages that had problems.

### One Qt binding per environment

If an environment already has a Qt binding, installing a package adds no other one. For example, mne-pipeline-hd or a package from GitHub that requires PyQt5 then uses the installed PySide6 through qtpy. Two bindings in one environment can load two Qt versions into one process, because qtpy prefers PyQt5 while matplotlib prefers PySide6. Only a binding you choose yourself is installed next to another one, and you are warned when that happens. This uses uv; with `--no-uv`, pip may still install a second binding, and you are warned.

### Faster installations with uv

Packages are installed with [uv](https://docs.astral.sh/uv/) (`uv pip ...`), which is much faster than pip. On the first installation into an environment, uv itself is installed there with pip. If that fails, the setup falls back to pip. Pass `--no-uv` to always use pip.

### GitHub links

- `https://github.com/owner/repo`: default branch
- `https://github.com/owner/repo/tree/<branch>`: a branch or tag
- `https://github.com/owner/repo/commit/<sha>`: a commit
- `https://github.com/owner/repo/pull/<number>`: a pull request
- anything starting with `git+` is passed to pip unchanged, e.g. `git+ssh://git@github.com/owner/repo.git@branch`

### Extras and dependency groups

Known packages are installed with the extras and dependency groups below; other projects are installed without them. The setup reads each project's `pyproject.toml`: a name it defines as an extra is installed as one (`.[test]`), and a [dependency group](https://packaging.python.org/en/latest/specifications/dependency-groups/) is installed with `--group test`. Names the project defines as neither are skipped with a note. With `--no-uv`, dependency groups need pip 25.1 or newer.

| Package | Extras / groups |
| --- | --- |
| mne (mne-python) | extra `full-no-qt`, groups `test,doc` (+ pre-commit hooks, installed with `pre-commit install --install-hooks`) |
| mne-qt-browser | `opengl,tests` |
| mne-bids | `full,test,doc` |
| mne-bids-pipeline | groups `dev,docs` |
| mne-connectivity | `test,doc` |
| mne-features | `test,doc` |
| mne-nodes | `test,docs` (+ pre-commit hooks) |

To change them, edit `EXTRAS` at the top of `mne_setup.py`.

### How conda is found

The launchers check, in this order:

1. the `MNE_SETUP_CONDA_ROOT` environment variable, to choose an installation yourself
2. `CONDA_EXE`, set when conda is initialized in the terminal
3. `conda` on `PATH`
4. `~/.conda/environments.txt`, conda's own list of environments, which includes the base installation
5. the default installation folders of Miniforge, Miniconda, Anaconda and Mambaforge (in the home folder, `%LOCALAPPDATA%`, `%ProgramData%`, `C:\`, `/opt`, `/usr/local`, `~/opt` and Homebrew)

If all of these fail, the launcher asks for the folder.

### Command line

All actions can be started without the menu:

```shell
mne_setup.bat update mnedev                   # Windows: update all development packages
bash mne_setup.sh add mnedev --projects ~/dev # Linux/macOS
```

Actions: `create`, `reinstall`, `delete`, `add`, `update`, `remove`, `refresh`, `info`. Options: `--projects <folder>`, `--conda-root <folder>`, `--no-uv`. The environment is optional and asked for when left out. `mne_setup.bat --help` shows all options.

## Acknowledgement

This script was created and modified with help from GitHub Copilot in Agent Mode and Claude Code.
