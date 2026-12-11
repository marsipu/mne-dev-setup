#!/bin/bash
# Starts the MNE development setup (mne_setup.py) with the Python of your conda
# installation, which is found automatically. Arguments are passed on, e.g.
#   bash mne_setup.sh update mnedev
# Set MNE_SETUP_CONDA_ROOT to use a specific conda installation.

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
conda_root=""

# Sets conda_root if the folder is a conda base installation.
try_root() {
    [[ -z "$conda_root" && -n "$1" && -x "$1/bin/python" && -e "$1/condabin/conda" ]] \
        && conda_root="$(cd "$1" && pwd)"
}

# 1. Explicit choice
try_root "$MNE_SETUP_CONDA_ROOT"
# 2. conda initialized in this shell (CONDA_EXE is <root>/bin/conda)
[[ -n "$CONDA_EXE" ]] && try_root "$(dirname "$(dirname "$CONDA_EXE")")"
# 3. conda on PATH (<root>/bin or <root>/condabin)
conda_path="$(type -P conda)"
[[ -n "$conda_path" ]] && try_root "$(dirname "$(dirname "$conda_path")")"
# 4. Environments known to conda (the list includes the base installation)
if [[ -z "$conda_root" && -f "$HOME/.conda/environments.txt" ]]; then
    while IFS= read -r line || [[ -n "$line" ]]; do
        try_root "${line%$'\r'}"
    done < "$HOME/.conda/environments.txt"
fi
# 5. Default installation folders (Linux, macOS installers and Homebrew, Docker)
for base in "$HOME" "$HOME/opt" /opt /usr/local /opt/homebrew/Caskroom/miniforge \
        /opt/homebrew/Caskroom/miniconda /usr/local/Caskroom/miniforge /usr/local/Caskroom/miniconda; do
    for name in miniforge3 miniconda3 anaconda3 mambaforge miniconda anaconda conda base; do
        try_root "$base/$name"
    done
done
# 6. Ask
if [[ -z "$conda_root" ]]; then
    echo "Could not find a conda installation automatically."
    read -r -p "Folder of your conda installation (e.g. ~/miniforge3): " conda_input
    try_root "${conda_input/#\~/$HOME}"
fi
if [[ -z "$conda_root" ]]; then
    echo "ERROR: No conda installation found. Install Miniforge or Miniconda first."
    exit 1
fi

exec "$conda_root/bin/python" "$script_dir/mne_setup.py" --conda-root "$conda_root" "$@"
